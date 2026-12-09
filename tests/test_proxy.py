"""The local egress proxy, tested offline: every upstream is a server on 127.0.0.1."""
import socket
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from leastpriv.contract import Contract, ContractError, dump
from leastpriv.demo import traffic
from leastpriv.demo.scenario import run_demo, sandbox
from leastpriv.demo.shopapp_mini import EXPECTED_DOMAINS, HOSTS
from leastpriv.engine import Normaliser
from leastpriv.pipeline import build_registry
from leastpriv.recorder import EgressProxy
from leastpriv.recorder.proxy import split_hostport

from .helpers import TmpCase, read_lines
from .test_cli import run


class _Upstream(BaseHTTPRequestHandler):
    seen: list = []

    def _reply(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        type(self).seen.append((self.command, self.path, self.headers.get("Host"), body))
        data = b"upstream says hi"
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _reply

    def log_message(self, *a):
        pass


class Base(TmpCase):
    def setUp(self):
        super().setUp()
        _Upstream.seen = []
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        self.upstream.daemon_threads = True
        threading.Thread(target=self.upstream.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(lambda: (self.upstream.shutdown(), self.upstream.server_close()))
        self.dialled: list = []

    def connect(self, host, port):
        """Every real destination is the local upstream; remember what the proxy asked for."""
        self.dialled.append((host, port))
        return socket.create_connection(self.upstream.server_address, timeout=5)

    def talk(self, proxy, payload: bytes) -> bytes:
        with socket.create_connection(proxy.address, timeout=5) as s:
            s.sendall(payload)
            chunks = []
            while True:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
        return b"".join(chunks)

    def approved(self, domains):
        c = Contract(application="app", allowed_domains=list(domains))
        c.approve("tester")
        return c


class Parsing(unittest.TestCase):
    def test_split_hostport(self):
        self.assertEqual(split_hostport("Example.COM.:8443", 443), ("example.com", 8443))
        self.assertEqual(split_hostport("example.com", 443), ("example.com", 443))
        self.assertEqual(split_hostport("[::1]:80", 443), ("::1", 80))
        for bad in ("", ":80", "a.example:0", "a.example:99999", "a.example:x"):
            with self.assertRaises(ValueError):
                split_hostport(bad, 443)


class Recording(Base):
    def test_connect_is_recorded_and_refused_by_default(self):
        with EgressProxy("shop") as p:
            reply = self.talk(p, b"CONNECT pay.shopapp.example:443 HTTP/1.1\r\nHost: pay.shopapp.example:443\r\n\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.1 403"))
        self.assertEqual(p.domains_seen(), {"pay.shopapp.example"})
        self.assertIn(" shop CONNECT pay.shopapp.example:443 recorded", p.raw_events()[0])
        self.assertEqual(self.dialled, [])

    def test_plain_http_is_recorded_and_refused_by_default(self):
        with EgressProxy("shop") as p:
            reply = self.talk(p, b"GET http://a.shopapp.example:8080/x HTTP/1.1\r\nHost: a.shopapp.example:8080\r\n\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.1 403"))
        self.assertIn("CONNECT a.shopapp.example:8080 recorded", p.raw_events()[0])
        self.assertEqual(_Upstream.seen, [])

    def test_tunnel_mode_records_and_forwards_connect(self):
        with EgressProxy("shop", tunnel=True, connect=self.connect) as p:
            with socket.create_connection(p.address, timeout=5) as s:
                s.sendall(b"CONNECT api.shopapp.example:80 HTTP/1.1\r\n\r\n")
                head = s.recv(4096)
                self.assertTrue(head.startswith(b"HTTP/1.1 200"))
                s.sendall(b"GET /v1 HTTP/1.1\r\nHost: api.shopapp.example\r\nConnection: close\r\n\r\n")
                body = b""
                while True:
                    d = s.recv(4096)
                    if not d:
                        break
                    body += d
        self.assertIn(b"upstream says hi", body)
        self.assertEqual(self.dialled, [("api.shopapp.example", 80)])
        self.assertIn("api.shopapp.example:80 recorded", p.raw_events()[0])

    def test_tunnel_mode_forwards_plain_http_in_origin_form(self):
        with EgressProxy("shop", tunnel=True, connect=self.connect) as p:
            reply = self.talk(p, b"POST http://api.shopapp.example/hook?a=1 HTTP/1.1\r\nHost: api.shopapp.example\r\n"
                                 b"Proxy-Connection: keep-alive\r\nContent-Length: 5\r\n\r\nhello")
        self.assertIn(b"upstream says hi", reply)
        self.assertEqual(_Upstream.seen, [("POST", "/hook?a=1", "api.shopapp.example", b"hello")])

    def test_chunked_request_body_is_refused(self):
        with EgressProxy("shop", tunnel=True, connect=self.connect) as p:
            reply = self.talk(p, b"POST http://a.shopapp.example/ HTTP/1.1\r\nHost: a.shopapp.example\r\n"
                                 b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.1 501"))
        self.assertEqual(_Upstream.seen, [])

    def test_loopback_is_forwarded_and_not_recorded(self):
        with EgressProxy("shop", connect=self.connect) as p:
            reply = self.talk(p, b"GET http://127.0.0.1:1/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertIn(b"upstream says hi", reply)
        self.assertEqual(p.raw_events(), [])

    def test_unreachable_upstream_gives_502_and_is_still_recorded(self):
        def refuse(host, port):
            raise OSError("no route")
        with EgressProxy("shop", tunnel=True, connect=refuse) as p:
            reply = self.talk(p, b"CONNECT x.shopapp.example:443 HTTP/1.1\r\n\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.1 502"))
        self.assertEqual(len(p.raw_events()), 1)

    def test_rubbish_requests_get_400_and_are_not_recorded(self):
        with EgressProxy("shop") as p:
            self.assertTrue(self.talk(p, b"hello\r\n\r\n").startswith(b"HTTP/1.1 400"))
            self.assertTrue(self.talk(p, b"GET /relative HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 400"))
            self.assertTrue(self.talk(p, b"CONNECT :80 HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 400"))
            self.assertTrue(self.talk(p, b"GET https://a.example/ HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 400"))
        self.assertEqual(p.raw_events(), [])

    def test_lines_are_appended_to_the_file_and_the_format_accepts_them(self):
        out = self.tmp / "sandbox.log"
        with EgressProxy("shop app", out) as p:
            self.talk(p, b"CONNECT a.shopapp.example:443 HTTP/1.1\r\n\r\n")
            self.talk(p, b"GET http://b.shopapp.example/ HTTP/1.1\r\n\r\n")
        lines = read_lines(out)
        self.assertEqual(lines, p.raw_events())
        norm = Normaliser(build_registry())
        for ln in lines:
            rec = norm.normalise(ln)
            self.assertEqual(rec["format"], "egress_proxy")
            self.assertEqual(rec["event"]["actor"]["process"]["name"], "shop_app")

    def test_concurrent_clients_are_all_recorded(self):
        with EgressProxy("shop") as p:
            threads = [threading.Thread(target=self.talk, args=(p, f"CONNECT h{i}.shopapp.example:443 HTTP/1.1\r\n\r\n".encode()))
                       for i in range(20)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(len(p.domains_seen()), 20)

    def test_env_points_at_the_proxy_and_spares_loopback(self):
        with EgressProxy("shop") as p:
            env = p.env()
            self.assertEqual(env["HTTPS_PROXY"], p.url)
            self.assertIn("127.0.0.1", env["NO_PROXY"])

    def test_stopped_proxy_has_no_address(self):
        p = EgressProxy("shop")
        with self.assertRaises(RuntimeError):
            p.url


class OnEvent(Base):
    def test_every_recorded_line_is_handed_to_the_callback_in_order(self):
        got = []
        with EgressProxy("shop", on_event=got.append) as p:
            self.talk(p, b"CONNECT a.example:443 HTTP/1.1\r\n\r\n")
            self.talk(p, b"GET http://b.example/ HTTP/1.1\r\n\r\n")
            seen = p.raw_events()
        self.assertEqual(got, seen)
        self.assertEqual([ln.split()[3] for ln in got], ["a.example:443", "b.example:80"])

    def test_loopback_is_not_reported(self):
        got = []
        with EgressProxy("shop", connect=self.connect, on_event=got.append) as p:
            self.talk(p, b"GET http://127.0.0.1:9/ HTTP/1.1\r\n\r\n")
        self.assertEqual(got, [])

    def test_if_the_callback_cannot_write_the_request_is_dropped_not_forwarded(self):
        def broken(line):
            raise OSError("disk full")
        with EgressProxy("shop", tunnel=True, connect=self.connect, on_event=broken) as p:
            reply = self.talk(p, b"GET http://ok.example/ HTTP/1.1\r\n\r\n")
        self.assertEqual(reply, b"")
        self.assertEqual(self.dialled, [])


class Enforcing(Base):
    def test_draft_contract_is_refused(self):
        with self.assertRaises(ContractError):
            EgressProxy("shop", contract=Contract(application="app", allowed_domains=["a.example"]))

    def test_allowed_passes_and_the_rest_is_blocked(self):
        c = self.approved(["ok.shopapp.example", "*.cdn.shopapp.example"])
        with EgressProxy("shop", contract=c, connect=self.connect) as p:
            ok = self.talk(p, b"GET http://ok.shopapp.example/ HTTP/1.1\r\n\r\n")
            cdn = self.talk(p, b"GET http://img.cdn.shopapp.example/ HTTP/1.1\r\n\r\n")
            bad = self.talk(p, b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")
        self.assertIn(b"upstream says hi", ok)
        self.assertIn(b"upstream says hi", cdn)
        self.assertTrue(bad.startswith(b"HTTP/1.1 403"))
        self.assertEqual(sorted(h for h, _ in self.dialled), ["img.cdn.shopapp.example", "ok.shopapp.example"])
        self.assertEqual(p.decisions(), {("ok.shopapp.example:80", "allowed"): 1,
                                         ("img.cdn.shopapp.example:80", "allowed"): 1,
                                         ("evil.example:443", "blocked"): 1})

    def test_a_running_proxy_can_switch_between_recording_and_enforcing(self):
        c = self.approved(["ok.shopapp.example"])
        with EgressProxy("shop", connect=self.connect) as p:
            first = self.talk(p, b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")        # recording: nothing leaves
            p.set_contract(c)
            ok = self.talk(p, b"GET http://ok.shopapp.example/ HTTP/1.1\r\n\r\n")
            bad = self.talk(p, b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")
            p.set_contract(None)
            again = self.talk(p, b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")
            with self.assertRaises(ContractError):                                       # a draft is still refused
                p.set_contract(Contract(application="app", allowed_domains=["x.example"]))
        self.assertTrue(first.startswith(b"HTTP/1.1 403"))
        self.assertIn(b"upstream says hi", ok)
        self.assertTrue(bad.startswith(b"HTTP/1.1 403"))
        self.assertTrue(again.startswith(b"HTTP/1.1 403"))
        self.assertEqual([h for h, _ in self.dialled], ["ok.shopapp.example"])
        self.assertEqual(p.decisions(), {("evil.example:443", "recorded"): 2,
                                         ("ok.shopapp.example:80", "allowed"): 1,
                                         ("evil.example:443", "blocked"): 1})

    def test_blocked_lines_feed_the_watcher_as_drift(self):
        from leastpriv.watcher import check_entries
        c = self.approved(["ok.shopapp.example"])
        out = self.tmp / "enf.log"
        with EgressProxy("shop", out, contract=c, connect=self.connect) as p:
            self.talk(p, b"GET http://ok.shopapp.example/ HTTP/1.1\r\n\r\n")
            self.talk(p, b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")
        norm = Normaliser(build_registry())
        entries = [{"i": i, "record": norm.normalise(ln)} for i, ln in enumerate(read_lines(out))]
        report = check_entries(c, entries)
        self.assertEqual([(k, v) for k, v, _ in report.unique()], [("domain", "evil.example")])


class WithShopApp(Base):
    def test_proxy_sees_exactly_what_the_audit_hook_saw(self):
        with sandbox("proxy") as (app, rec):
            traffic.run_tests(app.base_url)
            traffic.crawl(app.base_url)
        self.assertEqual(rec.domains_seen(), {HOSTS["images"], HOSTS["payments"]})
        with sandbox("proxy") as (app, rec):
            for step in (traffic.run_tests, traffic.crawl, traffic.user_added):
                step(app.base_url)
        self.assertEqual(rec.domains_seen(), set(EXPECTED_DOMAINS))
        self.assertTrue(all(ln.endswith(":443 recorded") for ln in rec.raw_events()))

    def test_unknown_recorder_name_is_rejected(self):
        with self.assertRaises(ValueError):
            with sandbox("nope"):
                pass


class Demo(TmpCase):
    def test_demo_with_the_proxy_recorder(self):
        out = run_demo(self.tmp / "d", say=lambda s: None, recorder="proxy")
        self.assertEqual(out["drift"], [("cloud_action", "s3:PutObject"),
                                        ("domain", "analytics.shopapp.example"),
                                        ("domain", "notifications.shopapp.example")])
        self.assertEqual(out["blocked"], ["analytics.shopapp.example", "notifications.shopapp.example"])
        self.assertTrue(out["edit_detected"] and out["truncation_with_anchor_detected"])
        self.assertFalse(out["truncation_without_anchor_detected"])

    def test_demo_rejects_unknown_recorder(self):
        with self.assertRaises(ValueError):
            run_demo(self.tmp / "x", say=lambda s: None, recorder="nope")


class Cli(Base):
    def test_proxy_command_runs_a_child_through_the_proxy_and_summarises(self):
        out_log = self.tmp / "run.log"
        child = ("import os,urllib.request as u\n"
                 "o=u.build_opener(u.ProxyHandler({'https':os.environ['HTTPS_PROXY']}))\n"
                 "try: o.open('https://cmd.shopapp.example/',timeout=5)\n"
                 "except OSError: pass\n")
        code, out, _ = run("proxy", "--application", "shop", "--out", out_log, "--", sys.executable, "-c", child)
        self.assertEqual(code, 0)
        self.assertIn("recording only", out)
        self.assertIn("cmd.shopapp.example:443", out)
        self.assertIn("cmd.shopapp.example:443 recorded", read_lines(out_log)[0])

    def test_failing_child_gives_exit_1_and_missing_command_gives_2(self):
        code, _, _ = run("proxy", "--application", "shop", "--", sys.executable, "-c", "raise SystemExit(3)")
        self.assertEqual(code, 1)
        code, _, err = run("proxy", "--application", "shop", "--", "no-such-program-leastpriv")
        self.assertEqual(code, 2)
        self.assertIn("command not found", err)

    def test_contract_must_be_approved_and_cannot_combine_with_tunnel(self):
        draft = Contract(application="shop", allowed_domains=["a.example"])
        path = self.tmp / "c.yaml"
        dump(draft, path)
        code, _, err = run("proxy", "--application", "shop", "--contract", path, "--", sys.executable, "-c", "pass")
        self.assertEqual(code, 2)
        self.assertIn("approved", err)
        draft.approve("tester")
        dump(draft, path)
        code, _, err = run("proxy", "--application", "shop", "--contract", path, "--tunnel", "--", sys.executable, "-c", "pass")
        self.assertEqual(code, 2)
        code, out, _ = run("proxy", "--application", "shop", "--contract", path, "--", sys.executable, "-c", "pass")
        self.assertEqual(code, 0)
        self.assertIn("enforcing the approved contract", out)

    def test_port_in_use_gives_exit_2(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            code, _, err = run("proxy", "--application", "shop", "--port", str(busy.getsockname()[1]), "--", sys.executable, "-c", "pass")
        self.assertEqual(code, 2)
        self.assertIn("could not start", err)

    def test_demo_command_with_proxy_recorder(self):
        code, out, _ = run("demo", "--workdir", self.tmp / "d", "--recorder", "proxy")
        self.assertEqual(code, 0)
        self.assertIn("ENFORCING", out)
        self.assertIn("BLOCKED", out)


if __name__ == "__main__":
    unittest.main()
