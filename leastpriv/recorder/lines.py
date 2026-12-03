"""The one line format every recorder writes (the `egress_proxy` format in leastpriv/formats/).

    <ISO time> <application> CONNECT <host>:<port> <decision>

`decision` is a single word: `recorded` (seen, nothing enforced), `allowed` or `blocked` (an approved
contract was being enforced). Plain HTTP requests are recorded as destinations too, so the method is
always CONNECT: the log says WHERE the application connected, not what it sent.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

_SAFE = re.compile(r"[^A-Za-z0-9._\-]")


def safe(text: str) -> str:
    """Make a host or application name safe for one whitespace-separated field."""
    return _SAFE.sub("_", text)


def is_loopback(host: str) -> bool:
    return host in ("", "localhost", "::1") or host.startswith("127.")


def stamp(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S") + f".{now.microsecond // 1000:03d}Z"


def format_line(application: str, host: str, port, decision: str = "recorded",
                now: datetime | None = None) -> str:
    port_txt = str(port) if isinstance(port, int) else "-"
    return f"{stamp(now)} {safe(application) or 'app'} CONNECT {safe(host)}:{port_txt} {decision}"
