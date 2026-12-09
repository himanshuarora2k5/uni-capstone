"""A real, local egress proxy: records where an application connects, and can enforce a contract.

Point any program that honours HTTP_PROXY / HTTPS_PROXY at it and every destination it asks for is
written as one line in the `egress_proxy` format (see lines.py), which the log engine already
understands. Three ways to run it:

    record, nothing leaves   the default. The destination is recorded and the request gets a 403, so
                             a sandboxed test run cannot reach (or change) anything real.
    record and pass through  tunnel=True. Recorded, then forwarded. For learning from a run that has
                             to talk to real services.
    enforce                  contract=<approved contract>. Allowed domains are forwarded (decision
                             `allowed`); everything else gets a 403 (decision `blocked`).

What it can and cannot do (be honest about this in the viva):
  * It sees only traffic from clients that use the proxy. A program that ignores the proxy variables,
    or uses raw TCP/UDP or its own DNS, is invisible to it. It is a recorder and a local guard rail,
    not a security boundary; the paper's design puts the real boundary in the network (ECS/VPC rules).
  * HTTPS is tunnelled, not decrypted: it knows the host and port, not the URL or the content.
  * Loopback destinations are forwarded and not recorded (an application talking to itself is not
    egress).
  * Plain-HTTP bodies with Transfer-Encoding: chunked are refused (501). Standard library only.
"""
from __future__ import annotations

import os
import select
import socket
import socketserver
import threading
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from ..contract.model import Contract, ContractError
from .lines import format_line, is_loopback, safe

MAX_HEAD = 64 * 1024
Connector = Callable[[str, int], socket.socket]
_REASONS = {400: "Bad Request", 403: "Forbidden", 501: "Not Implemented", 502: "Bad Gateway"}
_HOP_BY_HOP = {"proxy-connection", "connection", "proxy-authorization", "keep-alive"}


def split_hostport(target: str, default_port: int) -> tuple[str, int]:
    """'host', 'host:8080' or '[::1]:443' -> (lower-case host without trailing dot, port)."""
    target = target.strip()
    if target.startswith("["):
        host, _, rest = target[1:].partition("]")
        port_txt = rest[1:] if rest.startswith(":") else ""
    elif target.count(":") == 1:
        host, _, port_txt = target.partition(":")
    else:
        host, port_txt = target, ""
    host = host.lower().rstrip(".")
    if not host:
        raise ValueError("empty host")
    port = int(port_txt) if port_txt else default_port
    if not 0 < port < 65536:
        raise ValueError(f"bad port {port}")
    return host, port


def _pipe(a: socket.socket, b: socket.socket, timeout: float) -> None:
    """Copy bytes both ways until either side closes or goes quiet for `timeout` seconds."""
    socks = [a, b]
    while True:
        readable, _, broken = select.select(socks, [], socks, timeout)
        if broken or not readable:
            return
        for s in readable:
            data = s.recv(65536)
            if not data:
                return
            (b if s is a else a).sendall(data)


class _Handler(socketserver.StreamRequestHandler):
    server: "_Server"

    def handle(self) -> None:
        self.request.settimeout(self.server.proxy.timeout)
        try:
            self._serve()
        except (OSError, ValueError):
            pass                                    # a client that vanishes or sends rubbish is not our problem

    def _reply(self, status: int, text: str) -> None:
        body = (text + "\n").encode("utf-8")
        head = (f"HTTP/1.1 {status} {_REASONS[status]}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode("latin-1")
        self.wfile.write(head + body)
        self.wfile.flush()

    def _read_head(self) -> tuple[str, list[str]]:
        first = self.rfile.readline(MAX_HEAD + 1)
        if not first or len(first) > MAX_HEAD:
            raise ValueError("bad request line")
        total, headers = len(first), []
        while True:
            line = self.rfile.readline(MAX_HEAD + 1)
            total += len(line)
            if not line or total > MAX_HEAD:
                raise ValueError("bad headers")
            if line in (b"\r\n", b"\n"):
                break
            headers.append(line.decode("latin-1").rstrip("\r\n"))
        return first.decode("latin-1").rstrip("\r\n"), headers

    def _serve(self) -> None:
        proxy = self.server.proxy
        start, headers = self._read_head()
        pieces = start.split(" ", 2)
        if len(pieces) != 3:
            return self._reply(400, "bad request line")
        method, target, _ = pieces
        try:
            if method.upper() == "CONNECT":
                host, port = split_hostport(target, 443)
                parts = None
            else:
                parts = urlsplit(target)
                if parts.scheme.lower() != "http" or not parts.hostname:
                    return self._reply(400, "this is a proxy: send an absolute http:// URL, or CONNECT")
                host, port = parts.hostname.lower().rstrip("."), parts.port or 80
        except ValueError:
            return self._reply(400, "bad target")
        decision, forward = proxy._decide(host, port)
        if not forward:
            return self._reply(403, f"leastpriv: {host}:{port} {decision}")
        try:
            upstream = proxy._connect(host, port)
        except OSError:
            return self._reply(502, f"leastpriv: could not reach {host}:{port}")
        with upstream:
            upstream.settimeout(proxy.timeout)
            if parts is None:
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                _pipe(self.request, upstream, proxy.timeout)
            else:
                self._forward_http(upstream, method, parts, headers, host)

    def _forward_http(self, upstream: socket.socket, method: str, parts, headers: list[str], host: str) -> None:
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        out, length, has_host = [f"{method} {path} HTTP/1.1"], 0, False
        for h in headers:
            name = h.split(":", 1)[0].strip().lower()
            if name in _HOP_BY_HOP:
                continue
            if name == "transfer-encoding":
                return self._reply(501, "chunked request bodies are not supported")
            if name == "content-length":
                length = int(h.split(":", 1)[1].strip())
            has_host = has_host or name == "host"
            out.append(h)
        if not has_host:
            out.append(f"Host: {host}")
        out.append("Connection: close")
        upstream.sendall(("\r\n".join(out) + "\r\n\r\n").encode("latin-1"))
        if length:
            upstream.sendall(self.rfile.read(length))
        while True:
            data = upstream.recv(65536)
            if not data:
                break
            self.wfile.write(data)
        self.wfile.flush()


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = os.name != "nt"           # on Windows SO_REUSEADDR lets a second program share the port
    daemon_threads = True
    proxy: "EgressProxy"


class EgressProxy:
    """Context manager. `raw_events()` returns the recorded lines; `out_path` (optional) gets them too.

    `on_event(line)` (optional) is called for every recorded line, in order, before the request is forwarded or
    refused. If it raises OSError (say the evidence log cannot be written) the request is dropped: no evidence,
    no traffic.
    """

    def __init__(self, application: str, out_path: str | Path | None = None, *,
                 contract: Contract | None = None, tunnel: bool = False,
                 host: str = "127.0.0.1", port: int = 0,
                 connect: Connector | None = None, timeout: float = 10.0,
                 on_event: Callable[[str], None] | None = None):
        if contract is not None and contract.status != "approved":
            raise ContractError("the contract must be approved by a person before it can be enforced")
        self.application = safe(application) or "app"
        self.contract = contract
        self.tunnel = tunnel
        self.timeout = timeout
        self._bind = (host, port)
        self._connect_fn = connect
        self._out_path = out_path
        self._on_event = on_event
        self._fh = None
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.lines: list[str] = []

    # -- life cycle
    def start(self) -> "EgressProxy":
        if self._server is not None:
            return self
        self._server = _Server(self._bind, _Handler)
        self._server.proxy = self
        if self._out_path:
            self._fh = open(self._out_path, "a", encoding="utf-8", newline="\n")
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            if self._thread:
                self._thread.join(timeout=5)
            self._server = None
        if self._fh:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> "EgressProxy":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # -- addresses
    @property
    def address(self) -> tuple[str, int]:
        if self._server is None:
            raise RuntimeError("the proxy is not running")
        return self._server.server_address[:2]

    @property
    def url(self) -> str:
        host, port = self.address
        return f"http://{host}:{port}"

    def env(self) -> dict[str, str]:
        """Environment variables that make most programs use this proxy."""
        u = self.url
        return {"HTTP_PROXY": u, "HTTPS_PROXY": u, "http_proxy": u, "https_proxy": u,
                "NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1"}

    def set_contract(self, contract: Contract | None) -> None:
        """Switch between recording only (None) and enforcing an approved contract, while running."""
        if contract is not None and contract.status != "approved":
            raise ContractError("the contract must be approved by a person before it can be enforced")
        self.contract = contract

    # -- decisions and records
    def _connect(self, host: str, port: int) -> socket.socket:
        if self._connect_fn is not None:
            return self._connect_fn(host, port)
        return socket.create_connection((host, port), timeout=self.timeout)

    def _decide(self, host: str, port: int) -> tuple[str, bool]:
        if is_loopback(host):
            return "loopback", True
        if self.contract is None:
            decision, forward = "recorded", self.tunnel
        else:
            forward = self.contract.allows_domain(host)
            decision = "allowed" if forward else "blocked"
        line = format_line(self.application, host, port, decision)
        with self._lock:
            self.lines.append(line)
            if self._fh:
                self._fh.write(line + "\n")
                self._fh.flush()
            if self._on_event is not None:
                self._on_event(line)         # e.g. the workspace's evidence log; an OSError here drops the request
        return decision, forward

    def raw_events(self) -> list[str]:
        with self._lock:
            return list(self.lines)

    def domains_seen(self) -> set[str]:
        return {ln.split()[3].rsplit(":", 1)[0] for ln in self.raw_events()}

    def decisions(self) -> dict[tuple[str, str], int]:
        """(destination, decision) -> number of connections."""
        out: dict[tuple[str, str], int] = {}
        for ln in self.raw_events():
            parts = ln.split()
            key = (parts[3], parts[4])
            out[key] = out.get(key, 0) + 1
        return out
