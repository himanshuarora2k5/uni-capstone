"""ShopApp-mini: six routes, four outbound calls to reserved `.example` hosts.

    GET  /              home page; links to /products, /about, /checkout
    GET  /products      -> outbound call to the product-images host
    GET  /about         (no outbound call)
    GET  /checkout      -> outbound call to the payment host
    GET  /admin/export  -> outbound call to the analytics host   (not linked from any page)
    POST /webhook       -> outbound call to the notifications host (not linked from any page)

The "outbound call" is one of two things, and in both nothing real is contacted:
  * by default a DNS lookup of a reserved `.example` name (recorded and blocked by AuditRecorder;
    without a recorder it simply fails to resolve);
  * with `ShopApp(proxy_url=...)` a real HTTPS request sent through that proxy (EgressProxy), which
    records the destination and answers 403.
"""
from __future__ import annotations

import socket
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOSTS = {
    "images": "images.shopapp.example",
    "payments": "payments.shopapp.example",
    "analytics": "analytics.shopapp.example",
    "notifications": "notifications.shopapp.example",
}
EXPECTED_DOMAINS = frozenset(HOSTS.values())

_HOME = (
    "<html><body><h1>ShopApp-mini</h1>"
    '<a href="/products">Products</a> <a href="/about">About</a> <a href="/checkout">Checkout</a>'
    "</body></html>"
)


def call_out(host: str, proxy_url: str | None = None) -> None:
    """Stand-in for an outbound call. Failures are ignored: the app never needs the answer."""
    if proxy_url is None:
        try:
            socket.getaddrinfo(host, 443)
        except OSError:
            pass
        return
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    try:
        opener.open(f"https://{host}/", timeout=5).close()
    except (OSError, ValueError):           # URLError and HTTPError are OSErrors
        pass


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: str, ctype: str = "text/html") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/":
            self._send(200, _HOME)
        elif path == "/products":
            call_out(HOSTS["images"], self.server.proxy_url)
            self._send(200, "products", "text/plain")
        elif path == "/about":
            self._send(200, "about", "text/plain")
        elif path == "/checkout":
            call_out(HOSTS["payments"], self.server.proxy_url)
            self._send(200, "checkout", "text/plain")
        elif path == "/admin/export":
            call_out(HOSTS["analytics"], self.server.proxy_url)
            self._send(200, "export", "text/plain")
        elif path == "/webhook":
            self._send(405, "use POST", "text/plain")
        else:
            self._send(404, "not found", "text/plain")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.path.split("?", 1)[0] == "/webhook":
            call_out(HOSTS["notifications"], self.server.proxy_url)
            self._send(200, "ok", "text/plain")
        else:
            self._send(404, "not found", "text/plain")

    def log_message(self, *args) -> None:       # keep the console quiet
        pass


class ShopApp:
    """Context manager that serves the app on 127.0.0.1 (random free port).

    `proxy_url`: send the outbound calls through this HTTP proxy instead of looking names up.
    """

    def __init__(self, proxy_url: str | None = None):
        self.proxy_url = proxy_url

    def __enter__(self) -> "ShopApp":
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._server.proxy_url = self.proxy_url
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
