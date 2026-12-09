"""A tiny program for trying leastpriv. It calls a few made-up hosts through the proxy named in HTTP(S)_PROXY.

    python -m leastpriv -C shop-demo record  -- python samples/demo_client.py
    python -m leastpriv -C shop-demo enforce -- python samples/demo_client.py exfil.example

Extra command-line arguments are more hosts to call (the second command adds one that was never recorded, so an
enforced contract blocks it). The `.example` names never resolve, so nothing real is contacted: while recording the
proxy refuses every request (403), and for an allowed host it cannot find the server; the program just prints what
happened. What matters is the evidence log, not these messages.
"""
import os
import sys
import urllib.error
import urllib.request

URLS = ["https://api.shop.example/charge", "https://cdn.shop.example/logo.png", "http://metrics.shop.example/ping"]


def main(extra_hosts: list[str]) -> int:
    proxies = {k: os.environ[v] for k, v in (("https", "HTTPS_PROXY"), ("http", "HTTP_PROXY")) if v in os.environ}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    for url in URLS + [f"https://{h}/" for h in extra_hosts]:
        host = url.split("/")[2]
        try:
            opener.open(url, timeout=5)
            print(f"  {host}: reached")
        except urllib.error.HTTPError as exc:
            print(f"  {host}: the proxy answered {exc.code}")
        except urllib.error.URLError as exc:
            print(f"  {host}: failed ({exc.reason})")
        except OSError as exc:
            print(f"  {host}: failed ({exc})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
