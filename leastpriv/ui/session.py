"""One visitor's sandbox: a target app, the recorder, the evidence log, a contract and the watcher.

Everything here reuses the real modules (EgressProxy, Normaliser, ChainedLog, generate, check_entries); this file
only wires them together for the web page. The recorder never connects out: names the app asks for are
recorded and answered with 403 (or, when enforcing, allowed or blocked by the contract).
"""
from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from ..contract import ContractError, generate
from ..demo import traffic
from ..demo.shopapp_mini import ShopApp, call_out
from ..engine import Normaliser
from ..integrity import (ChainedLog, dump_entry, link_hash, read_anchor, read_entries, verify,
                         write_anchor)
from ..pipeline import build_registry
from ..recorder import EgressProxy
from ..watcher import check_entries

APP = "shopapp-mini"
MAX_EVENTS = 1500
EXEC_TIMEOUT = 30
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
ACTION_RE = re.compile(r"^[a-z0-9-]{2,30}:[A-Za-z][A-Za-z0-9]{1,60}$")
ROLE_ARN = "arn:aws:sts::000000000000:assumed-role/shopapp-sandbox/session"
SOURCES = ("tests", "crawl", "users", "call")


class UiError(Exception):
    """An error to show the user; `status` is the HTTP status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _refuse(host: str, port: int) -> socket.socket:
    raise OSError("the web demo never connects out")


def _now_iso() -> str:
    n = datetime.now(timezone.utc)
    return n.strftime("%Y-%m-%dT%H:%M:%S") + f".{n.microsecond // 1000:03d}Z"


def _result(r) -> dict:
    return {"ok": r.ok, "entries": r.entries, "bad_index": r.bad_index, "text": str(r)}


def _summary(rec: dict) -> str:
    ev = rec.get("event", {}) if isinstance(rec, dict) else {}
    api = ev.get("api", {}) if isinstance(ev, dict) else {}
    svc, op = (api.get("service") or {}).get("name"), api.get("operation")
    if svc and op:
        return f"cloud action {svc}:{op}"
    return str(rec.get("raw", ""))[:110]


class Session:
    def __init__(self, sid: str, registry, *, allow_exec: bool):
        self.sid = sid
        self.allow_exec = allow_exec
        self.dir = Path(tempfile.mkdtemp(prefix="leastpriv-ui-"))
        self.chain_path = self.dir / "evidence" / "evidence.chain.jsonl"
        self.anchor_path = self.dir / "anchors" / "evidence.anchor"      # stands for a place OUTSIDE the log store
        self.chain_path.parent.mkdir()
        self.anchor_path.parent.mkdir()
        self.norm = Normaliser(registry)
        self.lock = threading.RLock()
        self.touched = time.time()
        self.proxy = EgressProxy(APP, connect=_refuse).start()
        self.app = ShopApp(proxy_url=self.proxy.url).__enter__()
        self._init_state()

    # ---- state -----------------------------------------------------------
    def _init_state(self) -> None:
        self.phase = "sandbox"
        self.mode = "alert"
        self.feed: list[dict] = []
        self.contract = None
        self.prod_start = 0
        self.chain_len = 0
        self.snapshot: str | None = None
        self.tampered: str | None = None
        self._seen = len(self.proxy.raw_events())
        self.proxy.set_contract(None)

    def reset(self) -> None:
        with self.lock:
            for p in (self.chain_path, self.anchor_path):
                p.unlink(missing_ok=True)
            self._init_state()

    def close(self) -> None:
        for fn in (self.proxy.stop, lambda: self.app.__exit__(None, None, None)):
            try:
                fn()
            except Exception:
                pass
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---- recording -------------------------------------------------------
    def _append(self, raws: list[str]) -> None:
        with ChainedLog(self.chain_path) as log:
            for raw in raws:
                log.append(self.norm.normalise(raw))
            head, self.chain_len = log.head, len(log)
        write_anchor(self.anchor_path, head)

    def _sync(self) -> None:
        """Move whatever the proxy has recorded since last time into the feed and the evidence log."""
        lines = self.proxy.raw_events()[self._seen:]
        self._seen += len(lines)
        raws = []
        for line in lines:
            parts = line.split()
            self.feed.append({"n": len(self.feed) + 1, "kind": "network", "time": parts[0], "target": parts[3],
                              "decision": parts[4], "phase": self.phase})
            raws.append(line)
        if raws:
            self._append(raws)

    def _guard(self, extra: int = 10) -> None:
        if self.snapshot is not None:
            raise UiError(409, "The evidence log has been tampered with. Press Restore on the Evidence tab first.")
        if len(self.feed) + extra > MAX_EVENTS:
            raise UiError(429, "Event limit reached for this session. Press Reset to start over.")

    def traffic(self, kind: str, host: str | None = None) -> dict:
        with self.lock:
            self._guard()
            base = self.app.base_url
            if kind == "tests":
                traffic.run_tests(base)
            elif kind == "crawl":
                traffic.crawl(base)
            elif kind == "users":
                traffic.user_added(base)
            elif kind == "call":
                host = (host or "").strip()
                if not HOST_RE.match(host):
                    raise UiError(400, "Enter a host name such as pay.example.com (no http://, no port).")
                call_out(host, self.proxy.url)
            else:
                raise UiError(400, "unknown traffic source")
            before = len(self.feed)
            self._sync()
            return {"new": len(self.feed) - before}

    def cloud(self, action: str) -> dict:
        action = (action or "").strip()
        if not ACTION_RE.match(action):
            raise UiError(400, "Use the form service:Operation, for example s3:GetObject.")
        service, operation = action.split(":", 1)
        with self.lock:
            self._guard()
            self._sync()
            stamp = _now_iso()
            record = {"eventTime": stamp, "eventSource": f"{service}.amazonaws.com", "eventName": operation,
                      "awsRegion": "ap-south-1", "userIdentity": {"arn": ROLE_ARN}}
            self.feed.append({"n": len(self.feed) + 1, "kind": "cloud", "time": stamp, "target": action,
                              "decision": "observed", "phase": self.phase})
            self._append([json.dumps(record, separators=(",", ":"))])
            return {"new": 1}

    def events(self, since: int) -> list[dict]:
        with self.lock:
            self._sync()
            return [e for e in self.feed if e["n"] > since][:500]

    # ---- contract --------------------------------------------------------
    def _contract_view(self) -> dict | None:
        if self.contract is None:
            return None
        import yaml
        d = self.contract.to_dict()
        d["yaml"] = yaml.safe_dump(d, sort_keys=False, allow_unicode=True)
        return d

    def draft_contract(self) -> dict:
        with self.lock:
            if self.phase != "sandbox":
                raise UiError(409, "Production has started. Press Reset to draft a new contract.")
            self._sync()
            if self.chain_len == 0:
                raise UiError(400, "Nothing recorded yet. Use the Record tab first.")
            res = verify(self.chain_path)
            if not res.ok:
                raise UiError(409, f"The evidence log does not verify ({res}). Restore it first.")
            self.contract = generate((e["record"] for e in read_entries(self.chain_path)), APP, log_head=res.head)
            return self._contract_view()

    def remove_item(self, kind: str, value: str) -> dict:
        with self.lock:
            c = self.contract
            if c is None or c.status != "draft":
                raise UiError(409, "Only a draft contract can be edited.")
            items = c.allowed_domains if kind == "domain" else c.allowed_actions if kind == "action" else None
            if items is None or value not in items:
                raise UiError(404, "No such entry.")
            items.remove(value)
            return self._contract_view()

    def approve(self, by: str) -> dict:
        with self.lock:
            if self.contract is None:
                raise UiError(409, "Draft a contract first.")
            if self.contract.status == "approved":
                raise UiError(409, "Already approved.")
            try:
                self.contract.approve(by or "")
            except ContractError as exc:
                raise UiError(400, str(exc)) from exc
            return self._contract_view()

    # ---- production ------------------------------------------------------
    def start_production(self, mode: str) -> dict:
        with self.lock:
            if self.contract is None or self.contract.status != "approved":
                raise UiError(409, "A person must approve the contract before production starts.")
            self._sync()
            if self.phase != "production":
                self.phase, self.prod_start = "production", self.chain_len
            return self.set_mode(mode)

    def set_mode(self, mode: str) -> dict:
        with self.lock:
            if self.phase != "production":
                raise UiError(409, "Production has not started.")
            if mode not in ("alert", "block"):
                raise UiError(400, "mode must be alert or block")
            self._sync()
            self.mode = mode
            self.proxy.set_contract(self.contract if mode == "block" else None)
            return {"phase": self.phase, "mode": self.mode}

    def drift(self) -> dict | None:
        if self.phase != "production" or self.contract is None or self.chain_len <= self.prod_start:
            return {"checked": 0, "counts": {"domain": 0, "cloud_action": 0}, "unique": []} \
                if self.phase == "production" else None
        try:
            entries = list(read_entries(self.chain_path))[self.prod_start:]
        except ValueError:
            return None
        rep = check_entries(self.contract, entries)
        return {"checked": rep.entries_checked, "counts": rep.counts(),
                "unique": [{"type": t, "value": v, "count": n} for t, v, n in rep.unique()]}

    # ---- evidence log ----------------------------------------------------
    def chain(self) -> dict:
        with self.lock:
            self._sync()
            out = {"entries": self.chain_len, "tampered": self.tampered, "head": None, "anchor": None,
                   "chain_check": None, "anchor_check": None, "rows": []}
            if not self.chain_path.exists() or self.chain_len == 0:
                return out
            anchor = read_anchor(self.anchor_path) if self.anchor_path.exists() else None
            out["anchor"] = anchor
            out["chain_check"] = _result(verify(self.chain_path))
            out["anchor_check"] = _result(verify(self.chain_path, anchor)) if anchor else None
            try:
                entries = list(read_entries(self.chain_path))
            except ValueError:
                return out
            out["head"] = entries[-1].get("hash") if entries else None
            out["rows"] = [{"i": e.get("i"), "hash": str(e.get("hash", ""))[:12], "prev": str(e.get("prev", ""))[:12],
                            "format": e.get("record", {}).get("format"), "summary": _summary(e.get("record", {}))}
                           for e in entries[-80:]]
            return out

    def _entries_and_lines(self) -> tuple[list[dict], str]:
        text = self.chain_path.read_text(encoding="utf-8")
        return [json.loads(ln) for ln in text.splitlines() if ln.strip()], text

    @staticmethod
    def _edit(entry: dict) -> str:
        rec = entry["record"]
        ev = rec.get("event", {})
        host = (ev.get("dst_endpoint") or {}).get("hostname")
        if host:
            ev["dst_endpoint"]["hostname"] = "cdn.shopapp.example"
            rec["raw"] = rec.get("raw", "").replace(host, "cdn.shopapp.example")
            return f"changed the destination '{host}' to 'cdn.shopapp.example'"
        rec["raw"] = rec.get("raw", "") + " "
        return "added one space to the raw event"

    def tamper(self, kind: str, index: int | None = None) -> dict:
        with self.lock:
            self._sync()
            if self.chain_len < 3:
                raise UiError(400, "Record a few events first (at least 3).")
            if kind not in ("edit", "truncate", "rewrite"):
                raise UiError(400, "unknown attack")
            entries, text = self._entries_and_lines()
            if self.snapshot is None:
                self.snapshot = text
            idx = 1 if index is None else index
            if kind != "truncate" and not 0 <= idx < len(entries):
                raise UiError(400, f"Entry number must be between 0 and {len(entries) - 1}.")
            if kind == "edit":
                what = f"Edit entry {idx}: {self._edit(entries[idx])}. The stored hash was left alone."
            elif kind == "truncate":
                entries = entries[:-3]
                what = "Deleted the last 3 entries. What is left is still a valid chain."
            else:
                what = f"Rewrite from entry {idx}: {self._edit(entries[idx])}, then recomputed every hash from there to the end."
                prev = entries[idx]["prev"]
                for e in entries[idx:]:
                    e["prev"] = prev
                    e["hash"] = link_hash(prev, e["record"])
                    prev = e["hash"]
            self.chain_path.write_text("".join(dump_entry(e) + "\n" for e in entries), encoding="utf-8")
            self.tampered = kind
            return {"what": what}

    def restore(self) -> dict:
        with self.lock:
            if self.snapshot is not None:
                self.chain_path.write_text(self.snapshot, encoding="utf-8")
                self.snapshot = self.tampered = None
            return {"restored": True}

    # ---- log reader and command runner -------------------------------------
    def normalise(self, line: str) -> dict:
        line = (line or "").strip("\r\n")
        if not line.strip():
            raise UiError(400, "Paste one log line.")
        if len(line) > 5000:
            raise UiError(413, "That line is too long (limit 5000 characters).")
        return self.norm.normalise(line)

    def run_command(self, command: str) -> dict:
        if not self.allow_exec:
            raise UiError(403, "Running commands is disabled here (it is only available when the app runs on your own computer).")
        command = (command or "").strip()
        if not command or len(command) > 400:
            raise UiError(400, "Type a command (up to 400 characters).")
        with self.lock:
            self._guard()
        try:
            done = subprocess.run(command, shell=True, cwd=self.dir, env={**__import__("os").environ, **self.proxy.env()},
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=EXEC_TIMEOUT)
            output, code = (done.stdout + done.stderr).strip(), done.returncode
        except subprocess.TimeoutExpired:
            output, code = f"(stopped after {EXEC_TIMEOUT} seconds)", None
        with self.lock:
            before = len(self.feed)
            self._sync()
            return {"exit": code, "output": output[-3000:], "new": len(self.feed) - before}

    # ---- summary for the page header --------------------------------------
    def state(self) -> dict:
        with self.lock:
            self._sync()
            return {"phase": self.phase, "mode": self.mode, "events": len(self.feed), "chain_entries": self.chain_len,
                    "tampered": self.tampered, "contract": self._contract_view(), "drift": self.drift(),
                    "allow_exec": self.allow_exec, "app": APP, "max_events": MAX_EVENTS}


class SessionStore:
    """At most `max_sessions` live sandboxes; the least recently used one is closed first."""

    def __init__(self, *, allow_exec: bool, max_sessions: int = 8, idle_seconds: int = 1800):
        self.allow_exec = allow_exec
        self.max_sessions = max_sessions
        self.idle_seconds = idle_seconds
        self.registry = build_registry()
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def get(self, sid: str) -> Session:
        with self._lock:
            now = time.time()
            for key in [k for k, s in self._sessions.items() if k != sid and now - s.touched > self.idle_seconds]:
                self._sessions.pop(key).close()
            sess = self._sessions.get(sid)
            if sess is None:
                while len(self._sessions) >= self.max_sessions:
                    oldest = min(self._sessions, key=lambda k: self._sessions[k].touched)
                    self._sessions.pop(oldest).close()
                sess = self._sessions[sid] = Session(sid, self.registry, allow_exec=self.allow_exec)
            sess.touched = now
            return sess

    def close(self) -> None:
        with self._lock:
            for sess in self._sessions.values():
                sess.close()
            self._sessions.clear()
