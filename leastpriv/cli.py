"""Command line: python -m leastpriv <command> ...

Exit codes: 0 success / nothing found, 1 a finding (verification failed, drift found),
2 the command could not run (bad input, broken log when integrity was required).

Two ways to use it. With explicit files (`ingest --log run.jsonl`, `verify --log run.jsonl`, ...) every command works on
the files you name. Inside a workspace (`init` creates a `.leastpriv` folder, like `git init`) the same commands
default to that folder, and `ui` shows it live in the browser.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .contract import ContractError, dump, generate, load
from .engine import RegistryError
from .integrity import ChainError, read_anchor, read_entries, verify
from .pipeline import build_registry, ingest
from .recorder import EgressProxy
from .recorder.lines import is_loopback
from .watcher import check_entries
from .workspace import Workspace, WorkspaceError


def _anchor(args) -> str | None:
    if getattr(args, "anchor", None):
        return args.anchor.strip()
    if getattr(args, "anchor_file", None):
        return read_anchor(args.anchor_file)
    return None


def _add_anchor_args(p: argparse.ArgumentParser) -> None:
    g = p.add_mutually_exclusive_group()
    g.add_argument("--anchor", help="expected head hash (kept outside the log store)")
    g.add_argument("--anchor-file", help="file holding the expected head hash")


def cmd_formats(args) -> int:
    reg = build_registry(*args.registry)
    for f in reg.formats:
        print(f"{f.order:>4}  {f.name:<14} {f.kind:<6} {f.source}")
    return 0


def cmd_ingest(args) -> int:
    if args.log is None:
        if args.anchor_out:
            print("error: --anchor-out goes with --log; a workspace keeps its own anchor", file=sys.stderr)
            return 2
        ws = Workspace.open(args.workdir)
        stats, where = ws.ingest_files(args.files, *args.registry), f"workspace '{ws.application}'"
    else:
        reg = build_registry(*args.registry)
        stats, where = ingest(args.files, reg, args.log, anchor_out=args.anchor_out), args.log
    print(f"ingested {stats.events} events into {where}")
    for name, n in sorted(stats.per_format.items()):
        print(f"  {name:<14} {n}")
    if stats.blank_lines_skipped:
        print(f"  ({stats.blank_lines_skipped} blank lines skipped)")
    print(f"chain head: {stats.head}")
    if args.log is not None and args.anchor_out:
        print(f"anchor written to {args.anchor_out}  (keep it OUTSIDE the log store)")
    return 0


def cmd_verify(args) -> int:
    if args.log is None:
        ws = Workspace.open(args.workdir)
        anchor = _anchor(args)
        result = ws.verify() if anchor is None else verify(ws.chain_path, anchor=anchor)
    else:
        result = verify(args.log, anchor=_anchor(args))
    print(result)
    return 0 if result.ok else 1


def cmd_contract_generate(args) -> int:
    given = [args.log, args.app, args.output]
    if all(v is None for v in given):
        ws = Workspace.open(args.workdir)
        c = ws.draft_contract(force=args.force)
        print(f"draft contract written to {ws.contract_path}: "
              f"{len(c.allowed_domains)} domains, {len(c.allowed_actions)} cloud actions")
        print("review it (`leastpriv contract show`), then: leastpriv contract approve --by 'Your Name'")
        return 0
    if any(v is None for v in given):
        print("error: give all of --log, --app and -o, or none of them (inside a workspace)", file=sys.stderr)
        return 2
    head = None
    if not args.skip_verify:
        res = verify(args.log, anchor=_anchor(args))
        if not res.ok:
            print(f"refusing to build a contract from a log that fails verification: {res}", file=sys.stderr)
            return 2
        head = res.head
    records = (e["record"] for e in read_entries(args.log))
    contract = generate(records, application=args.app, log_head=head)
    dump(contract, args.output)
    print(f"draft contract written to {args.output}: "
          f"{len(contract.allowed_domains)} domains, {len(contract.allowed_actions)} cloud actions")
    print("review it, then: python -m leastpriv contract approve", args.output, "--by 'Your Name'")
    return 0


def cmd_contract_approve(args) -> int:
    if args.file is None:
        ws = Workspace.open(args.workdir)
        c = ws.approve(args.by)
        print(f"{ws.contract_path}: approved by {c.approved_by} at {c.approved_at}")
        return 0
    contract = load(args.file)
    contract.approve(args.by)
    dump(contract, args.file)
    print(f"{args.file}: approved by {contract.approved_by} at {contract.approved_at}")
    return 0


def cmd_contract_show(args) -> int:
    path = args.file
    if path is None:
        ws = Workspace.open(args.workdir)
        if not ws.contract_path.is_file():
            raise WorkspaceError("there is no contract yet: `leastpriv contract generate` drafts one")
        path = ws.contract_path
    c = load(path)
    print(f"application: {c.application}   status: {c.status}"
          + (f" (by {c.approved_by})" if c.approved_by else ""))
    print(f"evidence: {c.source.get('events', '?')} events, log head {str(c.source.get('log_head'))[:16]}...")
    print("allowed domains:")
    for d in c.allowed_domains:
        print(f"  {d}   (seen {c.evidence.get('domains', {}).get(d, '-')}x)")
    print("allowed cloud actions:")
    for a in c.allowed_actions:
        print(f"  {a}   (seen {c.evidence.get('actions', {}).get(a, '-')}x)")
    return 0


def cmd_watch(args) -> int:
    ws = None
    if args.contract is None and args.log is None:
        ws = Workspace.open(args.workdir)
        contract_file, log_file = ws.contract_path, ws.chain_path
        if not contract_file.is_file():
            raise WorkspaceError("there is no contract yet: `leastpriv contract generate` drafts one")
    elif args.contract is None or args.log is None:
        print("error: give both --contract and --log, or neither (inside a workspace)", file=sys.stderr)
        return 2
    else:
        contract_file, log_file = args.contract, args.log
    contract = load(contract_file)
    if contract.status != "approved" and not args.allow_draft:
        print(f"{contract_file} is a draft. A person must approve it first "
              "(`contract approve`), or pass --allow-draft for a trial run.", file=sys.stderr)
        return 2
    anchor = _anchor(args)
    res = ws.verify() if ws is not None and anchor is None else verify(log_file, anchor=anchor)
    if not res.ok:
        print(f"integrity check failed, so the log is not trusted: {res}", file=sys.stderr)
        return 2
    report = check_entries(contract, read_entries(log_file))
    if args.drift_out:
        with open(args.drift_out, "w", encoding="utf-8") as fh:
            for d in report.drift:
                fh.write(json.dumps(d.to_dict(), ensure_ascii=False) + "\n")
    if args.json:
        print(json.dumps({"entries_checked": report.entries_checked, "counts": report.counts(),
                          "drift": [d.to_dict() for d in report.drift]}, indent=2))
    else:
        print(f"integrity: {res}")
        print(f"checked {report.entries_checked} events against contract '{contract.application}' ({contract.status})")
        if not report.has_drift:
            print("no drift")
        else:
            c = report.counts()
            print(f"DRIFT: {c['domain']} destination event(s), {c['cloud_action']} cloud-action event(s) outside the contract")
            for kind, value, n in report.unique():
                print(f"  {kind:<13} {value}   x{n}")
    return 1 if report.has_drift else 0


def cmd_proxy(args) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if args.contract and args.tunnel:
        print("error: --tunnel only applies when recording; with --contract the contract decides", file=sys.stderr)
        return 2
    contract = load(args.contract) if args.contract else None
    try:
        proxy = EgressProxy(args.application, args.out, contract=contract, tunnel=args.tunnel, port=args.port)
        proxy.start()
    except OSError as exc:
        print(f"error: could not start the proxy on port {args.port}: {exc}", file=sys.stderr)
        return 2
    code = _drive(proxy, command, _mode_text(contract, args.tunnel))
    if args.out:
        print(f"lines written to {args.out}; next: python -m leastpriv ingest {args.out} --log <chain.jsonl>")
    return code


def _mode_text(contract, tunnel: bool) -> str:
    if contract is not None:
        return f"enforcing the approved contract (by {contract.approved_by}): other destinations get 403"
    if tunnel:
        return "recording and passing traffic through"
    return "recording only: every outbound request gets 403, nothing leaves"


def _drive(proxy: EgressProxy, command: list[str], mode: str) -> int:
    """Run `command` under the started proxy (or wait for Ctrl-C), stop it, print what it saw. Exit code 0/1/2."""
    code = 0
    try:
        print(f"proxy for '{proxy.application}' on {proxy.url}: {mode}")
        if command:
            try:
                code = 0 if subprocess.run(command, env={**os.environ, **proxy.env()}).returncode == 0 else 1
            except FileNotFoundError:
                print(f"error: command not found: {command[0]}", file=sys.stderr)
                code = 2
        else:
            print("point the program at it (HTTP_PROXY / HTTPS_PROXY), then press Ctrl-C to stop")
            try:
                while True:
                    time.sleep(0.5)
            except KeyboardInterrupt:
                print()
    finally:
        proxy.stop()
    seen = proxy.decisions()
    print(f"{len(proxy.raw_events())} outbound connection(s) seen, {len(seen)} distinct destination(s)")
    for (dest, decision), n in sorted(seen.items()):
        print(f"  {dest:<40} {decision:<9} x{n}")
    return code


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _run_in_workspace(args, enforce: bool) -> int:
    """`record` and `enforce`: the proxy writes every line straight into the workspace's evidence log."""
    ws = Workspace.open(args.workdir)
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    contract = None
    if enforce:
        contract = ws.contract()
        if contract is None or contract.status != "approved":
            print("error: enforcing needs an APPROVED contract in this workspace "
                  "(`leastpriv contract generate`, then `contract approve --by NAME`)", file=sys.stderr)
            return 2
    started = _now_iso()
    with ws.appender() as ap:
        try:
            proxy = EgressProxy(ws.application, None, contract=contract, tunnel=getattr(args, "tunnel", False),
                                port=args.port, on_event=ap.add)
            proxy.start()
        except OSError as exc:
            print(f"error: could not start the proxy on port {args.port}: {exc}", file=sys.stderr)
            return 2
        code = _drive(proxy, command, _mode_text(contract, getattr(args, "tunnel", False)))
        seen = proxy.decisions()
        ws.add_run("enforce" if enforce else "record", command, code if code in (0, 1) else None, started,
                   len(proxy.raw_events()), {f"{d}/{k}": n for (d, k), n in sorted(seen.items())})
    print(f"{len(proxy.raw_events())} event(s) added to the evidence log of '{ws.application}'")
    if enforce:
        print("next: leastpriv status    (blocked destinations show up as drift)")
    else:
        if code == 1:
            print("note: the command exited with an error. That is expected when it needs the network: "
                  "every outside request was refused (use --tunnel to let traffic through while recording).")
        print("next: leastpriv contract generate")
    return code


def cmd_record(args) -> int:
    return _run_in_workspace(args, enforce=False)


def cmd_enforce(args) -> int:
    return _run_in_workspace(args, enforce=True)


def cmd_init(args) -> int:
    ws = Workspace.init(Path(args.workdir) / (args.dir or "."), args.application, anchor_dir=args.anchor_dir)
    print(f"initialised a leastpriv workspace for '{ws.application}' in {ws.dir}")
    print(f"  evidence log: {ws.chain_path}")
    where = "(kept elsewhere, as you asked)" if ws.anchor_is_external else (
        "(same folder as the log: someone who can edit the log can edit this too; "
        "`init --anchor-dir PATH` keeps it somewhere else)")
    print(f"  anchor:       {ws.anchor_path} {where}")
    print("next: leastpriv record -- <the command that runs your tests>")
    return 0


def cmd_status(args) -> int:
    ws = Workspace.open(args.workdir)
    st = ws.status()
    if args.json:
        print(json.dumps(st, indent=2))
    else:
        ch, c, d = st["chain"], st["contract"], st["drift"]
        print(f"workspace  {st['root']}   application: {st['application']}")
        print(f"evidence   {st['events']} event(s); chain {'OK' if ch['ok'] else 'FAILED'}: {ch['text']}")
        print(f"anchor     {st['anchor_path']}" + ("" if st["anchor_external"] else "   (same folder as the log)"))
        if st["seen"]:
            print("seen:")
            for r in st["seen"][:15]:
                print(f"  {r['target']:<44} {r['decision']:<9} x{r['count']}")
        if c is None:
            print("contract   none yet (leastpriv contract generate)")
        elif "error" in c:
            print(f"contract   UNREADABLE: {c['error']}")
        else:
            who = f" by {c['approved_by']} at {c['approved_at']}" if c.get("approved_by") else ""
            print(f"contract   {c['status']}{who}: {len(c['allowed_domains'])} domain(s), {len(c['allowed_actions'])} cloud action(s)")
        if d is not None:
            print("drift      none" if not d["unique"] else f"drift      {len(d['unique'])} item(s) outside the contract:")
            for u in d["unique"]:
                print(f"  {u['type']:<13} {u['value']}   x{u['count']}")
        if st["runs"]:
            r = st["runs"][0]
            print(f"last run   {r['mode']} at {r['started']}: {r['events']} event(s), exit {r['exit']}")
    drift_found = bool(st["drift"] and st["drift"]["unique"])
    return 1 if (not st["chain"]["ok"] or drift_found) else 0


def _print_events(events: list[dict]) -> None:
    for e in events:
        print(f"{e['n']:>6}  {(e['time'] or '')[11:23]:<12} {e['kind']:<8} {e['target']:<44} {e['decision']}")


def cmd_log(args) -> int:
    ws = Workspace.open(args.workdir)
    events = ws.events(limit=10 ** 9)
    shown = events[-args.n:] if args.n > 0 else events
    _print_events(shown)
    if not args.follow:
        return 0
    last = events[-1]["n"] if events else 0
    try:
        while True:
            time.sleep(0.5)
            new = ws.events(since=last)
            if new:
                _print_events(new)
                last = new[-1]["n"]
    except KeyboardInterrupt:
        print()
    return 0


def cmd_ui(args) -> int:
    from .ui.server import serve
    port = args.port if args.port is not None else int(os.environ.get("PORT", "8765"))
    workspace = None
    if args.no_workspace:
        pass
    elif args.workspace is not None:
        workspace = Workspace.open(Path(args.workdir) / args.workspace)
    elif is_loopback(args.host):
        workspace = Workspace.discover(args.workdir)            # a hosted copy never exposes local folders
    try:
        return serve(args.host, port, demo_only=args.demo_only, open_browser=not args.no_browser,
                     workspace=workspace)
    except OSError as exc:
        print(f"error: could not start the web UI on {args.host}:{port}: {exc}", file=sys.stderr)
        return 2


def cmd_demo(args) -> int:
    from .demo.scenario import run_demo
    run_demo(args.workdir, recorder=args.recorder)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="leastpriv", description=__doc__.split("\n\n")[0])
    p.add_argument("--version", action="version", version=f"leastpriv {__version__}")
    p.add_argument("-C", dest="workdir", metavar="DIR", default=".",
                   help="run as if started in DIR, like git -C (workspace commands look for .leastpriv there and above)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="start a workspace here (a .leastpriv folder: evidence log, anchor, contract)",
                       description="Create a workspace, like `git init`. After this, record, contract, verify, watch, "
                                   "status, log and ui all work on this folder without file arguments.")
    s.add_argument("dir", nargs="?", help="folder to initialise (default: the current one)")
    s.add_argument("--application", required=True, help="name of the application being recorded")
    s.add_argument("--anchor-dir", help="keep the anchor in this folder instead of next to the log (it should live elsewhere)")
    s.set_defaults(func=cmd_init)

    for name, func, text in (("record", cmd_record, "run a command through the recording proxy and add what it reaches to the workspace"),
                             ("enforce", cmd_enforce, "run a command through the proxy enforcing the workspace's approved contract")):
        s = sub.add_parser(name, help=text, description=text + ". Put the command after --, for example:  "
                           f"leastpriv {name} -- python -m pytest")
        s.add_argument("--port", type=int, default=0, help="port for the proxy (default: a free one)")
        if name == "record":
            s.add_argument("--tunnel", action="store_true", help="also pass traffic through to the real servers")
        s.add_argument("command", nargs=argparse.REMAINDER, help="program to run (after --); omit to just run the proxy")
        s.set_defaults(func=func)

    s = sub.add_parser("status", help="summary of the workspace: evidence, contract, drift, last run")
    s.add_argument("--json", action="store_true", help="print everything as JSON")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("log", help="list the recorded events (like git log)")
    s.add_argument("-n", type=int, default=20, help="how many of the newest events (0 = all; default 20)")
    s.add_argument("--follow", "-f", action="store_true", help="keep printing new events until Ctrl-C")
    s.set_defaults(func=cmd_log)

    s = sub.add_parser("formats", help="list the registered log formats")
    s.add_argument("--registry", action="append", default=[], metavar="PATH", help="extra registry folder or file")
    s.set_defaults(func=cmd_formats)

    s = sub.add_parser("ingest", help="normalise raw events and append them to a hash-chained log")
    s.add_argument("files", nargs="+")
    s.add_argument("--log", help="chained log file (JSON Lines); appended to if it exists (default: the workspace's)")
    s.add_argument("--anchor-out", help="write the latest chain hash here (store it outside the log store)")
    s.add_argument("--registry", action="append", default=[], metavar="PATH", help="extra registry folder or file")
    s.set_defaults(func=cmd_ingest)

    s = sub.add_parser("verify", help="check the hash chain (and the anchor, if given)")
    s.add_argument("--log", help="log to check (default: the workspace's, against its anchor)")
    _add_anchor_args(s)
    s.set_defaults(func=cmd_verify)

    c = sub.add_parser("contract", help="draft, approve and show contracts")
    csub = c.add_subparsers(dest="contract_command", required=True)
    s = csub.add_parser("generate", help="draft a contract from a verified log (inside a workspace: no arguments)")
    s.add_argument("--log", help="log to read (give --log, --app and -o together, or none inside a workspace)")
    s.add_argument("--app", help="application name")
    s.add_argument("-o", "--output")
    s.add_argument("--force", action="store_true", help="workspace only: replace an already approved contract")
    s.add_argument("--skip-verify", action="store_true", help="do not verify the log first (not recommended)")
    _add_anchor_args(s)
    s.set_defaults(func=cmd_contract_generate)
    s = csub.add_parser("approve", help="mark a reviewed contract as approved")
    s.add_argument("file", nargs="?", help="contract file (default: the workspace's)")
    s.add_argument("--by", required=True, help="reviewer's name")
    s.set_defaults(func=cmd_contract_approve)
    s = csub.add_parser("show", help="print a contract")
    s.add_argument("file", nargs="?", help="contract file (default: the workspace's)")
    s.set_defaults(func=cmd_contract_show)

    s = sub.add_parser("watch", help="report events outside an approved contract (alert-only)")
    s.add_argument("--contract", help="contract file (give --contract and --log together, or neither inside a workspace)")
    s.add_argument("--log")
    s.add_argument("--drift-out", help="write drift events as JSON Lines")
    s.add_argument("--allow-draft", action="store_true", help="accept a contract that is not approved yet")
    s.add_argument("--json", action="store_true", help="print the report as JSON")
    _add_anchor_args(s)
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("demo", help="run the whole pipeline on the ShopApp-mini sample application")
    s.add_argument("--workdir", help="folder for the demo files (must be empty or not exist yet)")
    s.add_argument("--recorder", choices=("audit", "proxy"), default="audit",
                   help="audit = in-process hook (default); proxy = real local egress proxy")
    s.set_defaults(func=cmd_demo)

    s = sub.add_parser("ui", help="open the web UI: record, contract, enforce and evidence log in a browser",
                       description="Serve the web UI. On your own computer it also lets you type a command and watch "
                                   "where it tries to connect. With --host 0.0.0.0 (hosting) command running is off.")
    s.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1; use 0.0.0.0 when hosting)")
    s.add_argument("--port", type=int, help="port (default: $PORT if set, else 8765)")
    s.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    s.add_argument("--demo-only", action="store_true", help="never allow running commands, even locally")
    s.add_argument("--workspace", nargs="?", const=".", metavar="DIR",
                   help="show this workspace live (default: the one found from the current folder, if any)")
    s.add_argument("--no-workspace", action="store_true", help="do not show a workspace, only the playground")
    s.set_defaults(func=cmd_ui)

    s = sub.add_parser("proxy", help="run a local egress proxy that records (or enforces) outbound destinations",
                       description="Run a local HTTP/HTTPS proxy. Programs that honour HTTP_PROXY / HTTPS_PROXY are recorded "
                                   "as `egress_proxy` lines. Put the command to run after --, e.g.  "
                                   "leastpriv proxy --application shop --out sandbox.log -- python -m pytest")
    s.add_argument("--application", required=True, help="application name written into every line")
    s.add_argument("--out", help="append the recorded lines to this file (feed it to `ingest`)")
    s.add_argument("--port", type=int, default=0, help="port to listen on (default: a free one)")
    s.add_argument("--contract", help="enforce this APPROVED contract: allowed domains pass, the rest get 403")
    s.add_argument("--tunnel", action="store_true", help="when recording, also pass traffic through to the real servers")
    s.add_argument("command", nargs=argparse.REMAINDER, help="program to run through the proxy (after --)")
    s.set_defaults(func=cmd_proxy)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (RegistryError, ContractError, ChainError, WorkspaceError, FileNotFoundError, NotADirectoryError,
            IsADirectoryError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
