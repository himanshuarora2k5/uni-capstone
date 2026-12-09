"""HTTP layer of the web UI: one page plus a small JSON API. Standard library only.

With a workspace (`leastpriv ui --workspace`) the page also shows that folder live: GET /api/ws/status and
/api/ws/events, and POST /api/ws/draft and /api/ws/approve (the same calls as the matching commands). A workspace
is your local files, so it is only served on a loopback address, always behind the Host check below, and it is
read-only when commands are switched off (--demo-only).

Safety rules (the page can run commands on your computer when it is served locally):
  * commands are only enabled when the server is bound to a loopback address, and never with --demo-only;
  * when commands are enabled, requests must carry the server's own Host name (stops DNS-rebinding), and every
    API call needs the custom X-Session header (a web page on another site cannot send it without a CORS
    pre-flight, which this server never approves);
  * the recorder never connects out, so a hosted copy cannot be used to reach other machines.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..contract import ContractError
from ..integrity import ChainError
from ..recorder.lines import is_loopback
from ..workspace import Workspace, WorkspaceError
from .session import SOURCES, SessionStore, UiError

MAX_BODY = 20_000
SID_RE = re.compile(r"^[a-f0-9]{8,64}$")
INDEX = Path(__file__).parent / "static" / "index.html"


def _int(value, name: str, default=None):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise UiError(400, f"{name} must be a whole number")
    return value


class Handler(BaseHTTPRequestHandler):
    server_version = "leastpriv-ui"
    protocol_version = "HTTP/1.0"

    def log_message(self, *args) -> None:           # keep the terminal quiet
        pass

    # ---- plumbing -----------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise UiError(413, "request too large")
        if not length:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError as exc:
            raise UiError(400, "body must be JSON") from exc
        if not isinstance(data, dict):
            raise UiError(400, "body must be a JSON object")
        return data

    def _check_host(self) -> None:
        if (self.server.allow_exec or self.server.workspace) and self.headers.get("Host", "") not in self.server.local_hosts:
            raise UiError(403, "unexpected Host header")

    # ---- routing ------------------------------------------------------
    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def _handle(self, method: str) -> None:
        try:
            self._check_host()
            parts = urlsplit(self.path)
            if method == "GET" and parts.path in ("/", "/index.html"):
                self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
                return
            if not parts.path.startswith("/api/"):
                raise UiError(404, "not found")
            sid = self.headers.get("X-Session", "")
            if not SID_RE.match(sid):
                raise UiError(400, "missing or bad X-Session header")
            name = parts.path[len("/api/"):]
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            body = self._body() if method == "POST" else {}
            if name.startswith("ws/"):
                self._json(200, self._workspace(method, name[len("ws/"):], query, body))
                return
            self._json(200, self._dispatch(method, name, self.server.store.get(sid), query, body))
        except UiError as exc:
            self._json(exc.status, {"error": str(exc)})
        except Exception:                                    # never leak a traceback to the page
            traceback.print_exc(file=sys.stderr)
            self._json(500, {"error": "internal error"})

    def _workspace(self, method: str, name: str, q: dict, b: dict):
        ws = self.server.workspace
        if ws is None:
            raise UiError(404, "no workspace is open (start with: leastpriv ui --workspace)")
        try:
            if method == "GET":
                if name == "status":
                    return {**ws.status(), "writable": self.server.allow_exec}
                if name == "events":
                    since = int(q["since"]) if q.get("since", "").isdigit() else 0
                    return {"events": ws.events(since)}
            else:
                if not self.server.allow_exec:
                    raise UiError(403, "this workspace is read-only here (the server was started with --demo-only)")
                if name == "draft":
                    c = ws.draft_contract()
                    return {"drafted": True, "domains": len(c.allowed_domains), "actions": len(c.allowed_actions)}
                if name == "approve":
                    c = ws.approve(str(b.get("by", "")))
                    return {"approved": True, "by": c.approved_by}
        except (WorkspaceError, ContractError, ChainError) as exc:
            raise UiError(409, str(exc)) from None
        raise UiError(404, "unknown API call")

    @staticmethod
    def _dispatch(method: str, name: str, s, q: dict, b: dict):
        if method == "GET":
            if name == "state":
                return s.state()
            if name == "events":
                return {"events": s.events(int(q["since"]) if q.get("since", "").isdigit() else 0)}
            if name == "chain":
                return s.chain()
            if name == "formats":
                return {"formats": s.norm.registry.names()}
        else:
            if name == "traffic":
                if b.get("kind") not in SOURCES:
                    raise UiError(400, "unknown traffic source")
                return s.traffic(b["kind"], b.get("host"))
            if name == "cloud":
                return s.cloud(str(b.get("action", "")))
            if name == "contract/draft":
                return s.draft_contract()
            if name == "contract/remove":
                return s.remove_item(str(b.get("kind", "")), str(b.get("value", "")))
            if name == "contract/approve":
                return s.approve(str(b.get("by", "")))
            if name == "production":
                return s.start_production(str(b.get("mode", "alert")))
            if name == "mode":
                return s.set_mode(str(b.get("mode", "")))
            if name == "tamper":
                return s.tamper(str(b.get("kind", "")), _int(b.get("index"), "index"))
            if name == "restore":
                return s.restore()
            if name == "normalise":
                return s.normalise(str(b.get("line", "")))
            if name == "exec":
                return s.run_command(str(b.get("command", "")))
            if name == "reset":
                s.reset()
                return {"reset": True}
        raise UiError(404, "unknown API call")


class UiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"     # on Windows SO_REUSEADDR would let a second program share the port

    def __init__(self, address, store: SessionStore, workspace: Workspace | None = None):
        super().__init__(address, Handler)
        self.store = store
        self.workspace = workspace
        self.allow_exec = store.allow_exec
        port = self.server_address[1]
        self.local_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}

    def close(self) -> None:
        self.shutdown()
        self.server_close()
        self.store.close()


def make_server(host: str = "127.0.0.1", port: int = 0, *, allow_exec: bool | None = None,
                max_sessions: int = 8, workspace: Workspace | None = None) -> UiServer:
    if allow_exec is None:
        allow_exec = is_loopback(host)
    if allow_exec and not is_loopback(host):
        raise ValueError("commands can only be enabled on a loopback address")
    if workspace is not None and not is_loopback(host):
        raise ValueError("a workspace holds your local files, so it can only be shown on a loopback address")
    return UiServer((host, port), SessionStore(allow_exec=allow_exec, max_sessions=max_sessions), workspace)


def serve(host: str, port: int, *, demo_only: bool = False, open_browser: bool = True,
          workspace: Workspace | None = None) -> int:
    server = make_server(host, port, allow_exec=False if demo_only else None, workspace=workspace)
    shown = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    url = f"http://{shown}:{server.server_address[1]}"
    print(f"web UI on {url}   (commands {'enabled: local only' if server.allow_exec else 'disabled'}); Ctrl-C to stop")
    if workspace is not None:
        print(f"showing workspace '{workspace.application}' in {workspace.root} "
              f"({'read-only' if not server.allow_exec else 'live; approving here is the same as the command'})")
    if open_browser and server.allow_exec:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
        server.store.close()
    return 0
