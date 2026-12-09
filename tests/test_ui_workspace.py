"""The web app showing a workspace: the page reads the folder the commands wrote, and writes through the same calls."""
import http.client
import json
import pathlib
import threading
import unittest
import urllib.error
import urllib.request

import leastpriv.ui
from leastpriv.recorder.lines import format_line
from leastpriv.ui.server import make_server
from leastpriv.workspace import Workspace

from .helpers import TmpCase
from .test_cli import run

SID = "b" * 16


def line(host, decision="recorded"):
    return format_line("shop", host, 443, decision)


class Base(TmpCase):
    allow_exec = None

    def setUp(self):
        super().setUp()
        self.ws = Workspace.init(self.tmp, "shop")
        self.srv = make_server("127.0.0.1", 0, allow_exec=self.allow_exec, workspace=self.ws)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.srv.close)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"

    def call(self, path, body=None, sid=SID, expect=200):
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
        if sid is not None:
            headers["X-Session"] = sid
        req = urllib.request.Request(f"{self.base}/api/{path}", data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                status, payload = r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            status, payload = exc.code, json.loads(exc.read())
        self.assertEqual(status, expect, payload)
        return payload

    def record(self, *lines):
        with self.ws.appender() as ap:
            for ln in lines:
                ap.add(ln)


class Served(Base):
    def test_status_and_events_follow_what_the_commands_wrote(self):
        st = self.call("ws/status")
        self.assertEqual((st["application"], st["events"], st["writable"], st["chain"]["ok"]), ("shop", 0, True, True))
        self.record(line("a.example"), line("b.example"))
        self.assertEqual(self.call("ws/status")["events"], 2)
        ev = self.call("ws/events?since=0")["events"]
        self.assertEqual([(e["n"], e["target"], e["decision"]) for e in ev],
                         [(1, "a.example:443", "recorded"), (2, "b.example:443", "recorded")])
        self.record(line("c.example"))
        self.assertEqual([e["n"] for e in self.call("ws/events?since=2")["events"]], [3])
        self.assertEqual(self.call("ws/events?since=3")["events"], [])

    def test_drafting_and_approving_in_the_page_is_the_same_as_the_commands(self):
        self.call("ws/draft", {}, expect=409)                      # nothing recorded yet
        self.call("ws/approve", {"by": "Asha"}, expect=409)        # nothing drafted yet
        self.record(line("a.example"), line("b.example"))
        self.assertEqual(self.call("ws/draft", {}), {"drafted": True, "domains": 2, "actions": 0})
        self.assertEqual(self.ws.contract().status, "draft")       # the file the CLI reads
        self.call("ws/approve", {"by": " "}, expect=409)
        self.assertEqual(self.call("ws/approve", {"by": "Asha"})["by"], "Asha")
        st = self.call("ws/status")
        self.assertEqual((st["contract"]["status"], st["contract"]["approved_by"]), ("approved", "Asha"))
        self.assertEqual(st["drift"]["unique"], [])
        self.record(line("evil.example", "blocked"))
        st = self.call("ws/status")
        self.assertEqual(st["drift"]["unique"], [{"type": "domain", "value": "evil.example", "count": 1}])
        self.assertEqual(run("-C", self.tmp, "status")[0], 1)       # and the terminal sees the same drift

    def test_drafting_is_refused_while_a_record_run_is_still_writing(self):
        with self.ws.appender() as ap:
            ap.add(line("a.example"))
            err = self.call("ws/draft", {}, expect=409)
        self.assertIn("writing", err["error"])
        self.call("ws/draft", {})

    def test_a_tampered_log_is_reported_not_hidden(self):
        self.record(line("a.example"), line("b.example"))
        chain = self.ws.chain_path
        chain.write_text(chain.read_text(encoding="utf-8").replace("b.example", "x.example"), encoding="utf-8")
        st = self.call("ws/status")
        self.assertFalse(st["chain"]["ok"])
        self.assertEqual(st["chain"]["bad_index"], 1)
        self.assertEqual(st["events"], 2)
        self.call("ws/draft", {}, expect=409)

    def test_the_session_header_and_the_host_header_are_required(self):
        self.call("ws/status", sid=None, expect=400)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/api/ws/status", headers={"X-Session": SID, "Host": "evil.example"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()

    def test_unknown_calls_are_404(self):
        self.call("ws/nope", expect=404)
        self.call("ws/nope", {}, expect=404)

    def test_the_page_has_the_project_tab_and_asks_for_the_workspace(self):
        text = (pathlib.Path(leastpriv.ui.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
        for needle in ('id="tab-project"', 'api("ws/status")', 'api("ws/events?since="', 'api("ws/draft"', 'api("ws/approve"'):
            self.assertIn(needle, text)


class ReadOnly(Base):
    allow_exec = False

    def test_reading_works_writing_is_refused(self):
        self.record(line("a.example"))
        st = self.call("ws/status")
        self.assertFalse(st["writable"])
        self.assertEqual(self.call("ws/events?since=0")["events"][0]["target"], "a.example:443")
        self.call("ws/draft", {}, expect=403)
        self.call("ws/approve", {"by": "Asha"}, expect=403)
        self.assertIsNone(self.ws.contract())

    def test_the_host_check_still_applies_when_commands_are_off(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/api/ws/status", headers={"X-Session": SID, "Host": "evil.example"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()


class WithoutAWorkspace(TmpCase):
    def test_the_workspace_calls_are_404_and_the_playground_still_works(self):
        srv = make_server("127.0.0.1", 0)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(srv.close)
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/ws/status", headers={"X-Session": SID})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 404)
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/", timeout=10) as r:
            self.assertEqual(r.status, 200)

    def test_a_workspace_is_never_shown_on_a_public_address(self):
        ws = Workspace.init(self.tmp, "shop")
        with self.assertRaises(ValueError):
            make_server("0.0.0.0", 0, workspace=ws)

    def test_ui_command_refuses_a_folder_that_is_not_a_workspace(self):
        code, _, err = run("ui", "--workspace", self.tmp, "--no-browser")
        self.assertEqual(code, 2)
        self.assertIn("not inside a leastpriv workspace", err)


if __name__ == "__main__":
    unittest.main()
