"""Web UI: a live, browser-based walk through the whole pipeline (standard library only).

    python -m leastpriv ui            ->  http://127.0.0.1:8765

Layout: session.py holds one visitor's sandbox (target app, recorder, evidence log, contract, watcher),
server.py is the HTTP layer, static/index.html is the page.
"""
