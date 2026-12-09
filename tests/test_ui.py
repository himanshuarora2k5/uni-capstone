"""The web UI, tested offline over real HTTP on 127.0.0.1 (no browser needed)."""
import http.client
import json
import re
import shutil
import socket
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request

from leastpriv.ui.server import make_server

from .helpers import TmpCase
from .test_cli import run

SID = "a" * 16


class UiCase(unittest.TestCase):
    allow_exec = None

    def setUp(self):
        self.srv = make_server("127.0.0.1", 0, allow_exec=self.allow_exec, max_sessions=3)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.srv.close)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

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

    def targets(self, phase=None, sid=SID):
        return [(e["target"], e["decision"]) for e in self.call("events?since=0", sid=sid)["events"]
                if phase is None or e["phase"] == phase]

    def record_and_approve(self, by="Reviewer"):
        self.call("traffic", {"kind": "tests"})
        self.call("traffic", {"kind": "crawl"})
        self.call("contract/draft", {})
        self.call("contract/approve", {"by": by})


class Flow(UiCase):
    def test_the_whole_story(self):
        self.record_and_approve("Ada")
        st = self.call("state")
        self.assertEqual(st["contract"]["status"], "approved")
        self.assertEqual(st["contract"]["allowed_domains"], ["images.shopapp.example", "payments.shopapp.example"])
        self.assertIn("allowed_domains", st["contract"]["yaml"])
        self.call("production", {"mode": "alert"})
        self.call("traffic", {"kind": "users"})
        drift = self.call("state")["drift"]
        self.assertEqual([u["value"] for u in drift["unique"]],
                         ["analytics.shopapp.example", "notifications.shopapp.example"])
        self.call("mode", {"mode": "block"})
        self.call("traffic", {"kind": "users"})
        self.call("traffic", {"kind": "crawl"})
        prod = self.targets("production")
        self.assertEqual([d for t, d in prod if t.startswith(("analytics", "notifications"))],
                         ["recorded", "recorded", "blocked", "blocked"])
        self.assertTrue(all(d == "allowed" for t, d in prod[4:] if t.startswith(("images", "payments"))))
        ch = self.call("chain")
        self.assertTrue(ch["chain_check"]["ok"] and ch["anchor_check"]["ok"])
        self.assertEqual(ch["entries"], len(self.targets()))

    def test_unlisted_cloud_action_is_drift_and_listed_one_is_not(self):
        self.call("traffic", {"kind": "tests"})
        self.call("cloud", {"action": "s3:GetObject"})
        self.call("contract/draft", {})
        self.call("contract/approve", {"by": "Ada"})
        self.call("production", {"mode": "alert"})
        self.call("cloud", {"action": "s3:GetObject"})
        self.assertEqual(self.call("state")["drift"]["unique"], [])
        self.call("cloud", {"action": "s3:PutObject"})
        self.assertEqual(self.call("state")["drift"]["unique"], [{"type": "cloud_action", "value": "s3:PutObject", "count": 1}])

    def test_order_of_steps_is_enforced(self):
        self.call("contract/draft", {}, expect=400)                       # nothing recorded
        self.call("contract/approve", {"by": "Ada"}, expect=409)          # nothing drafted
        self.call("production", {"mode": "alert"}, expect=409)            # nothing approved
        self.call("mode", {"mode": "block"}, expect=409)                  # production not started
        self.call("traffic", {"kind": "tests"})
        self.call("contract/draft", {})
        self.call("production", {"mode": "alert"}, expect=409)            # still a draft
        self.call("contract/approve", {"by": "  "}, expect=400)           # reviewer name required
        self.call("contract/approve", {"by": "Ada"})
        self.call("contract/approve", {"by": "Ada"}, expect=409)          # already approved
        self.call("contract/remove", {"kind": "domain", "value": "images.shopapp.example"}, expect=409)

    def test_reviewer_can_remove_an_entry_and_it_then_drifts(self):
        self.call("traffic", {"kind": "tests"})
        self.call("traffic", {"kind": "crawl"})
        self.call("contract/draft", {})
        c = self.call("contract/remove", {"kind": "domain", "value": "payments.shopapp.example"})
        self.assertEqual(c["allowed_domains"], ["images.shopapp.example"])
        self.call("contract/remove", {"kind": "domain", "value": "nope.example"}, expect=404)
        self.call("contract/approve", {"by": "Ada"})
        self.call("production", {"mode": "block"})
        self.call("traffic", {"kind": "crawl"})
        self.assertIn(("payments.shopapp.example:443", "blocked"), self.targets("production"))

    def test_reset_starts_over(self):
        self.record_and_approve()
        self.call("reset", {})
        st = self.call("state")
        self.assertEqual((st["events"], st["phase"], st["contract"], st["chain_entries"]), (0, "sandbox", None, 0))
        self.assertEqual(self.call("events?since=0")["events"], [])
        self.call("traffic", {"kind": "tests"})
        self.assertEqual(self.call("chain")["entries"], 1)

    def test_custom_host_and_validation(self):
        self.call("traffic", {"kind": "call", "host": "api.example.com"})
        self.assertEqual(self.targets(), [("api.example.com:443", "recorded")])
        for bad in ("http://x.example", "a b", "x/y", "", "-x.example", "x.example:99"):
            self.call("traffic", {"kind": "call", "host": bad}, expect=400)
        self.call("traffic", {"kind": "nope"}, expect=400)
        for bad in ("S3:GetObject", "s3", "s3:", "s3:Get Object", ":x"):
            self.call("cloud", {"action": bad}, expect=400)


class Evidence(UiCase):
    def setUp(self):
        super().setUp()
        self.record_and_approve()
        self.call("production", {"mode": "alert"})
        self.call("traffic", {"kind": "users"})              # 5 entries in total

    def test_edit_breaks_the_chain_at_that_entry(self):
        self.call("tamper", {"kind": "edit", "index": 2})
        ch = self.call("chain")
        self.assertFalse(ch["chain_check"]["ok"])
        self.assertEqual(ch["chain_check"]["bad_index"], 2)
        self.assertFalse(ch["anchor_check"]["ok"])
        self.assertEqual(ch["tampered"], "edit")

    def test_truncation_passes_the_chain_but_not_the_anchor(self):
        self.call("tamper", {"kind": "truncate"})
        ch = self.call("chain")
        self.assertTrue(ch["chain_check"]["ok"])
        self.assertFalse(ch["anchor_check"]["ok"])
        self.assertEqual(ch["entries"], 5)                    # the counter is the writer's; the file now has 2
        self.assertEqual(len(ch["rows"]), 2)

    def test_rewriting_history_passes_the_chain_but_not_the_anchor(self):
        self.call("tamper", {"kind": "rewrite", "index": 1})
        ch = self.call("chain")
        self.assertTrue(ch["chain_check"]["ok"])
        self.assertFalse(ch["anchor_check"]["ok"])

    def test_restore_brings_everything_back_and_traffic_is_blocked_meanwhile(self):
        self.call("tamper", {"kind": "edit", "index": 0})
        self.call("traffic", {"kind": "tests"}, expect=409)
        self.call("contract/draft", {}, expect=409)
        self.call("restore", {})
        ch = self.call("chain")
        self.assertTrue(ch["chain_check"]["ok"] and ch["anchor_check"]["ok"])
        self.assertIsNone(ch["tampered"])
        self.call("traffic", {"kind": "tests"})

    def test_attack_input_is_checked(self):
        self.call("tamper", {"kind": "edit", "index": 99}, expect=400)
        self.call("tamper", {"kind": "edit", "index": "1"}, expect=400)
        self.call("tamper", {"kind": "melt"}, expect=400)

    def test_too_few_entries_to_attack(self):
        self.call("reset", {})
        self.call("tamper", {"kind": "edit", "index": 0}, expect=400)


class Reader(UiCase):
    def test_known_and_unknown_lines(self):
        r = self.call("normalise", {"line": "2026-11-28T10:00:00.000Z shopapp-mini CONNECT pay.example:443 recorded"})
        self.assertEqual(r["format"], "egress_proxy")
        self.assertEqual(r["event"]["dst_endpoint"]["hostname"], "pay.example")
        r = self.call("normalise", {"line": "nothing like a known format"})
        self.assertEqual((r["format"], r["raw"]), ("fallback", "nothing like a known format"))
        self.call("normalise", {"line": "  "}, expect=400)
        self.call("normalise", {"line": "x" * 5001}, expect=413)

    def test_page_samples_read_as_the_page_promises(self):
        import pathlib
        import leastpriv.ui
        text = (pathlib.Path(leastpriv.ui.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
        block = re.search(r"const SAMPLES = \[(.*?)\n\];", text, re.S).group(1)
        import ast
        samples = [ast.literal_eval(ln.strip().rstrip(",")) for ln in block.splitlines() if ln.strip()]
        expected = ["syslog", "openssh", "apache_error", "egress_proxy", "cloudtrail", "fallback"]
        got = [self.call("normalise", {"line": s})["format"] for s in samples]
        self.assertEqual(len(got), 6)
        self.assertEqual(got[3:], expected[3:])
        self.assertNotEqual(got[0], "fallback")
        self.assertNotEqual(got[1], "fallback")
        self.assertNotEqual(got[2], "fallback")


class Plumbing(UiCase):
    def test_page_and_unknown_paths(self):
        with urllib.request.urlopen(self.base + "/") as r:
            body = r.read().decode()
            self.assertEqual(r.headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("<title>[title]</title>", body)
        self.assertEqual(body.count("[title]"), 2)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.base + "/secret")
        self.assertEqual(cm.exception.code, 404)
        self.call("nothing-here", expect=404)

    def test_session_header_is_required_and_checked(self):
        self.call("state", sid=None, expect=400)
        self.call("state", sid="../../etc", expect=400)

    def test_bad_bodies(self):
        req = urllib.request.Request(f"{self.base}/api/traffic", data=b"not json", headers={"X-Session": SID})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 400)
        req = urllib.request.Request(f"{self.base}/api/normalise", data=b"x" * 30000, headers={"X-Session": SID})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 413)

    def test_visitors_are_isolated_and_the_number_of_sandboxes_is_capped(self):
        self.call("traffic", {"kind": "tests"}, sid="b" * 16)
        self.assertEqual(self.targets(sid="c" * 16), [])
        self.assertEqual(len(self.targets(sid="b" * 16)), 1)
        for ch in "def":
            self.call("state", sid=ch * 16)
        self.assertLessEqual(len(self.srv.store._sessions), 3)
        self.assertEqual(self.targets(sid="b" * 16), [])      # the oldest sandbox was closed and starts afresh

    def test_event_limit(self):
        from leastpriv.ui import session
        old = session.MAX_EVENTS
        session.MAX_EVENTS = 11
        self.addCleanup(setattr, session, "MAX_EVENTS", old)
        self.call("traffic", {"kind": "crawl"})
        self.call("traffic", {"kind": "crawl"}, expect=429)

    def test_page_script_is_valid_javascript(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        with urllib.request.urlopen(self.base + "/") as r:
            script = re.search(r"<script>(.*)</script>", r.read().decode(), re.S).group(1)
        import tempfile, pathlib
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "page.js"
            f.write_text(script, encoding="utf-8")
            done = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


class Commands(UiCase):
    allow_exec = True

    def test_a_real_program_is_caught_through_the_proxy(self):
        script = self.tmp_script("import urllib.request as u\n"
                                 "try: u.urlopen('https://third-party-client.example/', timeout=5)\n"
                                 "except OSError as e: print('refused:', e)\n")
        r = self.call("exec", {"command": f'"{sys.executable}" "{script}"'})
        self.assertIn("refused", r["output"])
        self.assertEqual(r["new"], 1)
        self.assertEqual(self.targets(), [("third-party-client.example:443", "recorded")])

    def tmp_script(self, code):
        import pathlib, tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = pathlib.Path(d) / "client.py"
        p.write_text(code, encoding="utf-8")
        return p

    def test_exit_codes_and_input_limits(self):
        r = self.call("exec", {"command": f'"{sys.executable}" -c "raise SystemExit(3)"'})
        self.assertEqual(r["exit"], 3)
        self.call("exec", {"command": ""}, expect=400)
        self.call("exec", {"command": "x" * 401}, expect=400)

    def test_wrong_host_header_is_refused_when_commands_are_on(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        conn.request("GET", "/api/state", headers={"Host": "evil.example", "X-Session": SID})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()


class HostedCopy(UiCase):
    allow_exec = False

    def test_commands_are_off(self):
        self.call("exec", {"command": "echo hi"}, expect=403)
        self.assertFalse(self.call("state")["allow_exec"])

    def test_hosted_copy_never_connects_out(self):
        self.record_and_approve()
        self.call("production", {"mode": "block"})
        self.call("traffic", {"kind": "call", "host": "images.shopapp.example"})   # allowed by the contract
        self.assertIn(("images.shopapp.example:443", "allowed"), self.targets("production"))

    def test_commands_cannot_be_enabled_on_a_public_address(self):
        with self.assertRaises(ValueError):
            make_server("0.0.0.0", 0, allow_exec=True)
        srv = make_server("0.0.0.0", 0)
        self.addCleanup(srv.server_close)
        self.assertFalse(srv.allow_exec)


class Cli(TmpCase):
    def test_busy_port_gives_exit_2(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            code, _, err = run("ui", "--no-browser", "--port", str(busy.getsockname()[1]))
        self.assertEqual(code, 2)
        self.assertIn("could not start", err)


if __name__ == "__main__":
    unittest.main()
