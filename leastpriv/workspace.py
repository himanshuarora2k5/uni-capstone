"""A leastpriv workspace: a project folder that the command line writes and the web page reads (like `.git`).

    .leastpriv/
        config.json     application name, creation time, where the anchor is kept
        chain.jsonl     the evidence log: hash-chained, one JSON line per recorded event
        anchor          the latest chain head, written after every event
        contract.yaml   the contract (a draft until a person approves it)
        runs.jsonl      one line per `record` / `enforce` run: when, what, how it ended
        writer.lock     held while a command is appending to the chain (two writers would corrupt it)

Every command works on this folder and `leastpriv ui --workspace` shows the same folder live, so the page always
reflects what the terminal did. Approving in the page and `leastpriv contract approve` are the same call.

Honest limit: by default the anchor sits next to the chain, so someone who can edit the chain can edit the anchor
too. `leastpriv init --anchor-dir PATH` keeps it somewhere else (another disk, a mounted share); the paper's design
keeps it in a different cloud account.
"""
from __future__ import annotations

import json
import os
import re
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .contract import Contract, ContractError, dump, generate, load
from .engine import Normaliser, get_path, iter_raw_events
from .integrity import GENESIS, ChainedLog, VerifyResult, read_anchor, verify, write_anchor
from .observe import ACTION, DOMAIN, observations
from .pipeline import IngestStats, build_registry
from .watcher import DriftReport, check_entries

DIRNAME = ".leastpriv"
CONFIG_VERSION = 1
APP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T")


class WorkspaceError(Exception):
    """Something the person can fix: no workspace here, a second writer, a refused overwrite."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def discover_root(start: str | Path = ".") -> Path | None:
    """Walk up from `start` to the nearest folder that holds a workspace (like git does)."""
    here = Path(start).resolve()
    for d in (here, *here.parents):
        if (d / DIRNAME / "config.json").is_file():
            return d
    return None


class _Lock:
    """An exclusive lock the operating system drops by itself if the process dies."""

    def __init__(self, path: Path):
        self.path = path
        self.fh = None

    def acquire(self) -> None:
        fh = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            raise WorkspaceError("another leastpriv command is writing to this workspace right now; "
                                 "wait for it to finish (two writers would corrupt the evidence log)") from None
        self.fh = fh

    def release(self) -> None:
        if self.fh is not None:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self.fh.close()
            self.fh = None


def _refused(record: dict) -> bool:
    """A line the proxy refused while enforcing a contract: it must never be drafted back into one."""
    return record.get("format") == "egress_proxy" and str(record.get("raw", "")).split()[-1:] == ["blocked"]


def entry_view(entry: dict) -> dict:
    """One chain entry as the small dict the terminal and the page both show."""
    rec = entry.get("record", {})
    ev = rec.get("event", {}) if isinstance(rec, dict) else {}
    raw = str(rec.get("raw", "")) if isinstance(rec, dict) else ""
    obs = observations(rec) if isinstance(rec, dict) else []
    kind, target, decision = "other", raw[:110], "observed"
    for k, v in obs:
        if k == ACTION:
            kind, target = "cloud", v
        elif k == DOMAIN and kind != "cloud":
            port = get_path(ev, "dst_endpoint.port")
            kind, target = "network", f"{v}:{port}" if port else v
    if rec.get("format") == "egress_proxy" and len(raw.split()) >= 5:
        decision = raw.split()[-1]
    when = get_path(ev, "metadata.original_time")
    return {"n": entry["i"] + 1, "kind": kind, "target": target, "decision": decision,
            "time": when if isinstance(when, str) and ISO_RE.match(when) else "",
            "format": rec.get("format", "") if isinstance(rec, dict) else ""}


class Appender:
    """Normalise raw lines and append them to the chain at once, keeping the anchor current. Thread-safe.

    Holds the workspace's writer lock until closed.
    """

    def __init__(self, ws: "Workspace", *extra_registry: str | Path):
        self.ws = ws
        self._lock = _Lock(ws.dir / "writer.lock")
        self._lock.acquire()
        try:
            self._log = ChainedLog(ws.chain_path)
        except Exception:
            self._lock.release()
            raise
        self._norm = Normaliser(build_registry(*extra_registry))
        self._mu = threading.Lock()
        self.count = 0
        self.per_format: Counter = Counter()

    def add(self, raw: str) -> dict:
        with self._mu:
            rec = self._norm.normalise(raw)
            self._log.append(rec)
            self._log.flush()
            write_anchor(self.ws.anchor_path, self._log.head)
            self.count += 1
            self.per_format[rec["format"]] += 1
        return rec

    @property
    def head(self) -> str:
        return self._log.head

    def close(self) -> None:
        with self._mu:
            self._log.close()
            self._lock.release()

    def __enter__(self) -> "Appender":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class Workspace:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.dir = self.root / DIRNAME
        cfg = self.dir / "config.json"
        if not cfg.is_file():
            raise WorkspaceError(f"{self.root} is not a leastpriv workspace (run `leastpriv init --application NAME` first)")
        try:
            self.config = json.loads(cfg.read_text(encoding="utf-8"))
            self.application = str(self.config["application"])
            anchor = str(self.config.get("anchor", "anchor"))
        except (ValueError, KeyError, TypeError):
            raise WorkspaceError(f"{cfg} is damaged (not valid JSON, or no application name)") from None
        self.chain_path = self.dir / "chain.jsonl"
        self.contract_path = self.dir / "contract.yaml"
        self.runs_path = self.dir / "runs.jsonl"
        a = Path(anchor)
        self.anchor_path = a if a.is_absolute() else self.dir / a
        self._cache: tuple | None = None

    # ---- creating and finding ------------------------------------------------
    @classmethod
    def init(cls, root: str | Path, application: str, anchor_dir: str | Path | None = None) -> "Workspace":
        if not APP_RE.match(application or ""):
            raise WorkspaceError("the application name must be 1 to 64 letters, digits, dots, dashes or underscores")
        root = Path(root).resolve()
        d = root / DIRNAME
        if (d / "config.json").exists():
            raise WorkspaceError(f"{root} is already a leastpriv workspace")
        anchor = "anchor"
        if anchor_dir is not None:
            ad = Path(anchor_dir).resolve()
            ad.mkdir(parents=True, exist_ok=True)
            target = ad / f"{application}.anchor"
            if target.exists():
                raise WorkspaceError(f"{target} already exists; use another --anchor-dir")
            anchor = str(target)
        d.mkdir(parents=True, exist_ok=True)
        (d / "chain.jsonl").touch()
        config = {"version": CONFIG_VERSION, "application": application, "created": _now(), "anchor": anchor}
        (d / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        ws = cls(root)
        write_anchor(ws.anchor_path, GENESIS)
        return ws

    @classmethod
    def discover(cls, start: str | Path = ".") -> "Workspace | None":
        root = discover_root(start)
        return cls(root) if root else None

    @classmethod
    def open(cls, start: str | Path = ".") -> "Workspace":
        ws = cls.discover(start)
        if ws is None:
            raise WorkspaceError("this folder is not inside a leastpriv workspace (run `leastpriv init --application NAME`, "
                                 "or use -C DIR to point at one)")
        return ws

    @property
    def anchor_is_external(self) -> bool:
        try:
            self.anchor_path.relative_to(self.dir)
            return False
        except ValueError:
            return True

    # ---- writing ---------------------------------------------------------------
    def appender(self, *extra_registry: str | Path) -> Appender:
        return Appender(self, *extra_registry)

    def ingest_files(self, files, *extra_registry: str | Path) -> IngestStats:
        """Append every raw event in `files` to the evidence log (same rules as the `ingest` command)."""
        stats = IngestStats()
        with self.appender(*extra_registry) as ap:
            for f in files:
                counters: dict = {}
                for raw in iter_raw_events(f, counters):
                    ap.add(raw)
                stats.blank_lines_skipped += counters.get("blank", 0)
            stats.events, stats.per_format, stats.head = ap.count, ap.per_format, ap.head
        return stats

    def add_run(self, mode: str, command: list[str], exit_code: int | None, started: str, events: int,
                decisions: dict) -> None:
        line = {"mode": mode, "command": command, "exit": exit_code, "started": started, "ended": _now(),
                "events": events, "decisions": decisions}
        with self.runs_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    def _write_contract(self, c: Contract) -> None:
        tmp = self.contract_path.with_suffix(".yaml.tmp")
        dump(c, tmp)
        os.replace(tmp, self.contract_path)

    def draft_contract(self, force: bool = False) -> Contract:
        existing = self.contract()
        if existing is not None and existing.status == "approved" and not force:
            raise WorkspaceError(f"an approved contract (by {existing.approved_by}) already exists; "
                                 "drafting a new one replaces it and it must be approved again. Use --force to do that")
        lock = _Lock(self.dir / "writer.lock")
        lock.acquire()                      # not while a `record` run is still appending
        try:
            res = self.verify()
            if not res.ok:
                raise WorkspaceError(f"refusing to build a contract from a log that fails verification: {res}")
            records = [e["record"] for e in self._entries() if not _refused(e["record"])]
            if not records:
                raise WorkspaceError("nothing has been recorded yet: run `leastpriv record -- <command>` first")
            c = generate(records, self.application, log_head=res.head)
            self._write_contract(c)
            return c
        finally:
            lock.release()

    def approve(self, by: str) -> Contract:
        c = self.contract()
        if c is None:
            raise WorkspaceError("there is no contract yet: draft one first (`leastpriv contract generate`)")
        if c.status == "approved":
            raise WorkspaceError(f"the contract is already approved (by {c.approved_by})")
        c.approve(by)                       # ContractError when the name is empty
        self._write_contract(c)
        return c

    # ---- reading ---------------------------------------------------------------
    def contract(self) -> Contract | None:
        return load(self.contract_path) if self.contract_path.is_file() else None

    def _entries(self) -> Iterator[dict]:
        """Entries that parse, without trusting them (a tampered log must still be displayable)."""
        try:
            fh = self.chain_path.open(encoding="utf-8")
        except OSError:
            return
        with fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and isinstance(e.get("i"), int) and isinstance(e.get("record"), dict):
                    yield e

    def verify(self) -> VerifyResult:
        res = verify(self.chain_path, anchor=read_anchor(self.anchor_path) if self.anchor_path.is_file() else None)
        if res.ok and not self.anchor_path.is_file():
            return VerifyResult(False, res.entries, res.head, None, f"the anchor file {self.anchor_path} is missing")
        return res

    def events(self, since: int = 0, limit: int = 500) -> list[dict]:
        out = []
        for e in self._entries():
            if e["i"] >= since:
                out.append(entry_view(e))
                if len(out) >= limit:
                    break
        return out

    def drift(self) -> DriftReport | None:
        c = self.contract()
        if c is None or c.status != "approved":
            return None
        return check_entries(c, self._entries())

    def runs(self, limit: int = 10) -> list[dict]:
        if not self.runs_path.is_file():
            return []
        out = []
        for line in self.runs_path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out[-limit:][::-1]

    def _stamp(self) -> tuple:
        def mt(p: Path):
            try:
                s = p.stat()
                return (s.st_mtime_ns, s.st_size)
            except OSError:
                return None
        return tuple(mt(p) for p in (self.chain_path, self.anchor_path, self.contract_path, self.runs_path))

    def status(self) -> dict:
        stamp = self._stamp()
        if self._cache is not None and self._cache[0] == stamp:
            return self._cache[1]
        res = self.verify()
        formats: Counter = Counter()
        seen: Counter = Counter()
        n = 0
        for e in self._entries():
            n += 1
            v = entry_view(e)
            formats[v["format"]] += 1
            seen[(v["kind"], v["target"], v["decision"])] += 1
        rows = [{"kind": k, "target": t, "decision": d, "count": c} for (k, t, d), c in seen.most_common(40)]
        cview, drift = None, None
        try:
            contract = self.contract()
            if contract is not None:
                import yaml
                cview = contract.to_dict()
                cview["yaml"] = yaml.safe_dump(cview, sort_keys=False, allow_unicode=True)
            drift = self.drift()
        except ContractError as exc:                 # a hand-edited, broken contract.yaml must not hide the rest
            cview = {"error": str(exc)}
        status = {
            "root": str(self.root), "application": self.application, "created": self.config.get("created"),
            "anchor_path": str(self.anchor_path), "anchor_external": self.anchor_is_external,
            "events": n, "formats": dict(formats), "seen": rows,
            "chain": {"ok": res.ok, "entries": res.entries, "bad_index": res.bad_index, "text": str(res),
                      "head": res.head},
            "contract": cview,
            "drift": None if drift is None else {
                "checked": drift.entries_checked, "total": len(drift.drift),
                "unique": [{"type": t, "value": v, "count": c} for t, v, c in drift.unique()]},
            "runs": self.runs(),
        }
        self._cache = (stamp, status)
        return status
