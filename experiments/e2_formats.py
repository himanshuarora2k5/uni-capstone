"""E2: how accurately does the log engine normalise events?

Data: the 2,000-line samples of the Linux, OpenSSH and Apache logs from Loghub, each with its
ground-truth structured CSV. Only header fields are scored (the same fields the paper lists):

    Linux    7 fields: month, day, time, host, process, process id, message
    OpenSSH  6 fields: month, day, time, host, process id, message   (Loghub has no process name)
    Apache   3 fields: time, level, message

A field is correct when the value the registered format extracts equals Loghub's value after
trimming whitespace (a missing process id counts as correct when Loghub's cell is empty too).
Reported per dataset: lines matched by a registered format, field agreement, and the share of
lines whose scored fields are ALL correct. A second check registers only the Apache format and
ingests the Linux sample: every line should go to the fallback and none may be lost.

The header fields are a fixed split of each line, so a high score shows that the registry works.
It does not measure template extraction, which the log-parsing benchmarks measure.

Loghub's own column names are misleading for two datasets: in the Linux CSV the column called
"Level" holds the host name, and in the OpenSSH CSV the column called "Component" holds the host.

    python -m experiments.e2_formats --data loghub
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
from pathlib import Path

from leastpriv.engine import Normaliser, default_registry_dir, iter_raw_events, load_registry
from leastpriv.integrity import read_entries
from leastpriv.pipeline import build_registry, ingest

DATASETS = ("Linux", "OpenSSH", "Apache")


def _dig(event: dict, *path: str):
    cur = event
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _clean(value) -> str:
    return "" if value is None else str(value).strip()


def _month_day_time(event: dict) -> tuple[str, str, str]:
    parts = _clean(_dig(event, "metadata", "original_time")).split()
    return tuple(parts + [""] * (3 - len(parts)))[:3]  # type: ignore[return-value]


def _syslog_fields(event: dict) -> dict[str, str]:
    month, day, clock = _month_day_time(event)
    return {"month": month, "day": day, "time": clock,
            "host": _clean(_dig(event, "device", "hostname")),
            "pid": _clean(_dig(event, "actor", "process", "pid")),
            "message": _clean(event.get("message"))}


def linux_ours(event: dict) -> dict[str, str]:
    out = _syslog_fields(event)
    out["process"] = _clean(_dig(event, "actor", "process", "name"))
    return out


def openssh_ours(event: dict) -> dict[str, str]:
    return _syslog_fields(event)


def apache_ours(event: dict) -> dict[str, str]:
    return {"time": _clean(_dig(event, "metadata", "original_time")),
            "level": _clean(event.get("severity")),
            "message": _clean(event.get("message"))}


# Loghub column for each scored field (see the note on misleading column names above).
SPEC = {
    "Linux": (linux_ours, {"month": "Month", "day": "Date", "time": "Time", "host": "Level",
                           "process": "Component", "pid": "PID", "message": "Content"}),
    "OpenSSH": (openssh_ours, {"month": "Date", "day": "Day", "time": "Time", "host": "Component",
                               "pid": "Pid", "message": "Content"}),
    "Apache": (apache_ours, {"time": "Time", "level": "Level", "message": "Content"}),
}


class DataError(Exception):
    """The Loghub files are missing or do not line up."""


def _paths(data_dir: Path, name: str) -> tuple[Path, Path]:
    raw, truth = data_dir / f"{name}_2k.log", data_dir / f"{name}_2k.log_structured.csv"
    for p in (raw, truth):
        if not p.is_file():
            raise DataError(f"{p} not found. E2 needs {name}_2k.log and {name}_2k.log_structured.csv "
                            f"from https://github.com/logpai/loghub in the folder {data_dir}")
    return raw, truth


def score_dataset(data_dir: Path, name: str, registry=None) -> dict:
    raw_path, truth_path = _paths(data_dir, name)
    ours, columns = SPEC[name]
    norm = Normaliser(registry or build_registry())
    raw_lines = list(iter_raw_events(raw_path))
    with truth_path.open(newline="", encoding="utf-8") as fh:
        truth = list(csv.DictReader(fh))
    if len(raw_lines) != len(truth):
        raise DataError(f"{name}: {len(raw_lines)} log lines but {len(truth)} ground-truth rows")
    matched = lines_all_correct = fields_correct = 0
    wrong: dict[str, int] = {k: 0 for k in columns}
    examples: list[str] = []
    for line, row in zip(raw_lines, truth):
        rec = norm.normalise(line)
        if rec["format"] != "fallback":
            matched += 1
        got = ours(rec["event"])
        ok_line = True
        for field_name, column in columns.items():
            if _clean(got.get(field_name)) == _clean(row.get(column)):
                fields_correct += 1
            else:
                ok_line = False
                wrong[field_name] += 1
                if len(examples) < 5:
                    examples.append(f"line {row.get('LineId')}: {field_name}: ours={got.get(field_name)!r} "
                                    f"loghub={_clean(row.get(column))!r}")
        lines_all_correct += ok_line
    return {"dataset": name, "lines": len(raw_lines), "matched": matched,
            "fields_per_line": len(columns), "fields_correct": fields_correct,
            "fields_total": len(raw_lines) * len(columns), "lines_all_correct": lines_all_correct,
            "wrong_by_field": {k: v for k, v in wrong.items() if v}, "examples": examples}


def fallback_check(data_dir: Path) -> dict:
    """Register only the Apache format, ingest the Linux sample: all lines to the fallback, none lost."""
    only_apache = load_registry(default_registry_dir() / "apache_error.json")
    raw_path, _ = _paths(data_dir, "Linux")
    expected = list(iter_raw_events(raw_path))
    with tempfile.TemporaryDirectory(prefix="leastpriv-e2-") as tmp:
        log = Path(tmp) / "linux.jsonl"
        stats = ingest([raw_path], only_apache, log)
        stored = [e["record"]["raw"] for e in read_entries(log)]
    return {"lines": len(expected), "events": stats.events, "fallback": stats.fallback,
            "raw_preserved": sum(1 for a, b in zip(stored, expected) if a == b) if len(stored) == len(expected) else 0}


def apache_format_lines() -> int:
    return len((default_registry_dir() / "apache_error.json").read_text(encoding="utf-8").splitlines())


def run(data_dir: str | Path) -> dict:
    data_dir = Path(data_dir)
    return {"datasets": [score_dataset(data_dir, n) for n in DATASETS],
            "fallback": fallback_check(data_dir), "apache_format_lines": apache_format_lines()}


def _pct(n: int, total: int) -> str:
    value = 100.0 * n / total
    return f"{value:.0f}%" if value == int(value) else f"{value:.2f}%"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", default="loghub", help="folder with the six Loghub files (default: loghub)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        result = run(args.data)
    except DataError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"{'Dataset':<9} {'Lines':>6}  {'Matched by a format':<22} {'Field agreement':<28} Whole-line agreement")
    for d in result["datasets"]:
        print(f"{d['dataset']:<9} {d['lines']:>6}  "
              f"{d['matched']:>5} ({_pct(d['matched'], d['lines'])}){'':<8} "
              f"{d['fields_correct']:>6} of {d['fields_total']} ({_pct(d['fields_correct'], d['fields_total'])}){'':<4} "
              f"{d['lines_all_correct']} of {d['lines']} ({_pct(d['lines_all_correct'], d['lines'])})")
    for d in result["datasets"]:
        for ex in d["examples"]:
            print(f"  mismatch in {d['dataset']}: {ex}")
    fb = result["fallback"]
    print(f"\nOnly the Apache format registered, Linux sample: {fb['fallback']} of {fb['lines']} lines to the "
          f"fallback; {fb['events']} events produced; {fb['raw_preserved']} raw lines preserved unchanged")
    print(f"apache_error.json is {result['apache_format_lines']} lines long")
    return 0


if __name__ == "__main__":
    sys.exit(main())
