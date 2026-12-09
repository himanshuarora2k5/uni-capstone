"""Least-privilege contracts from sandboxed runs, with a tamper-evident OCSF-mapped log.

Package layout (one folder per pipeline stage, see docs/ARCHITECTURE.md):

    engine      log engine: format registry + normaliser (OCSF-shaped events)
    integrity   hash-chained log, anchor, verifier
    recorder    sources of raw events (in-process audit hook; local egress proxy that can also enforce)
    contract    contract generator, contract file (YAML) reader/writer
    watcher     drift detection: compares events with an approved contract
    workspace   the project folder (.leastpriv) the commands write: evidence log, anchor, contract, runs
    ui          the web app: playground sessions, and the Project tab that shows a workspace live
"""

__version__ = "0.4.0"
