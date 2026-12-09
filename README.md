# [title]

> Working package name: `leastpriv` (the project name is still open; see "Renaming the project" in `CONTRIBUTING.md`).

A deployment-pipeline step that runs a newly built application in a sandbox with test traffic, records the
outbound domains and cloud actions it uses, and turns that record into a **reviewable least-privilege
contract**. In production a watcher flags anything outside the approved contract. Every observation goes
through one log engine that maps events to OCSF-shaped records and stores them in a **hash-chained,
tamper-evident log**.

This repository is built so that each release **adds to** the previous one: the pieces below are real
stages of the full system, not a throw-away demo. See `docs/ARCHITECTURE.md` and `docs/ROADMAP.md`.

## Status: v0.3.0

Everything below runs locally on files, with no cloud account.

| Stage (paper section)              | In v0.3.0                                                                                   | Not yet (release)            |
|------------------------------------|---------------------------------------------------------------------------------------------|------------------------------|
| Log engine (4.2)                   | JSON format registry, parser with fallback, 4 formats: BSD syslog, Apache error, egress-proxy line, CloudTrail record | more formats, OCSF severity/time normalisation (v0.4) |
| Integrity (4.3)                    | hash chain, anchor, verifier that names the first bad entry                                  | history-tree option, field-level provenance (v0.8) |
| Sandbox and recorder (4.1)         | local egress proxy: records, passes through or enforces an approved contract; plus an in-process audit hook | container sandbox with no other route out (v0.4), AWS ECS Fargate + CloudTrail (v0.5) |
| Contract generator (4.4)           | draft YAML contract from a verified log, reviewer approval step                              | IAM role via Access Analyzer + enforcement (v0.6) |
| Drift detection (4.5)              | alert-only watcher; refuses a log that fails verification; web app with live feed, drift, tamper test | Prometheus metrics, Grafana alerts (v0.7), full dashboard (v0.8) |
| AI layer (4.6)                     | -                                                                                            | v0.9                          |

## Quick start

Needs Python 3.10 or newer and one package (`PyYAML`, used only for contract files). The log engine,
integrity layer and experiments use the standard library only.

```bash
git clone <repo-url> && cd <repo-folder>
python -m venv .venv
# Windows:      .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt

python -m unittest discover -s tests -t .      # all tests
python -m leastpriv ui                         # the web app: opens http://127.0.0.1:8765 in your browser
python -m leastpriv demo                       # the same pipeline in the terminal (about 1 second)
```

Developed and tested on Python 3.13; CI runs 3.10, 3.12 and 3.13 on Linux. Python 3.14 has not been tried yet.

## Commands

```text
python -m leastpriv formats                                   list registered log formats
python -m leastpriv ingest FILE... --log run.jsonl --anchor-out ../anchors/run.anchor
python -m leastpriv verify --log run.jsonl --anchor-file ../anchors/run.anchor
python -m leastpriv contract generate --log run.jsonl --app NAME -o contract.yaml
python -m leastpriv contract show contract.yaml
python -m leastpriv contract approve contract.yaml --by "Reviewer Name"
python -m leastpriv watch --contract contract.yaml --log prod.jsonl [--drift-out drift.jsonl]
python -m leastpriv ui [--port N] [--no-browser] [--demo-only]
python -m leastpriv demo [--workdir DIR] [--recorder audit|proxy]
python -m leastpriv proxy --application NAME [--out sandbox.log] [--contract contract.yaml | --tunnel] [-- COMMAND ARGS]
```

`ui` serves the web app (record, contract, enforce, evidence log, log reader). On your own computer it can also run a
command you type, with the recorder as its proxy; with `--host 0.0.0.0` (hosting, see `docs/DEPLOY.md`) that is switched off.

`proxy` starts the local egress proxy. With a command after `--` it runs that command with `HTTP_PROXY` / `HTTPS_PROXY`
pointing at the proxy, then prints which destinations it tried to reach. Without `--contract` it only records (every
request gets 403, nothing leaves); with an approved contract it lets the listed domains through and blocks the rest.

Exit codes: `0` fine, `1` a finding (verification failed / drift found), `2` could not run (bad input, or the log
did not verify when `watch` / `contract generate` needed it to). A walkthrough with the files in `samples/` is in
`docs/DEMO.md`.

Experiments (each prints a table; `--json` for raw numbers):

```text
python -m experiments.e3_integrity [--timing] [--source Linux_2k.log]   tamper detection (+ timing)
python -m experiments.e6_pilot [--recorder proxy]                         coverage pilot on ShopApp-mini
python -m experiments.e2_formats --data loghub                            log normalisation vs Loghub ground truth
```

## Layout

```text
leastpriv/            the package: engine/ integrity/ recorder/ contract/ watcher/ demo/ + cli.py pipeline.py observe.py
leastpriv/formats/    one JSON file per log format (add a file = support a new format)
experiments/          runners that reproduce the paper's experiments
samples/              tiny synthetic inputs (not real telemetry)
tests/                unittest suite
docs/                 ARCHITECTURE, ROADMAP, TASKS, DEMO, SETUP_GITHUB, PAPER_ALIGNMENT (CONTRIBUTING.md is in the root)
```

## Honest limits of v0.3.0

- The proxy sees only programs that use it (`HTTP_PROXY` / `HTTPS_PROXY`). A program that ignores those variables, or uses
  raw sockets, is invisible to it, so it is a recorder and a local guard rail, not a security boundary. HTTPS is
  tunnelled, so only host and port are known. The audit hook sees only DNS lookups made by Python code in the same
  process. Neither sees cloud actions; the cloud actions in the web app and the demo are simulated (no AWS account is connected).
- The web app keeps one sandbox per browser tab in memory and a hosted copy sleeps when idle; it is a demonstration surface, not a multi-user product.
- CloudTrail event names are not always identical to IAM action names (the full system uses IAM Access Analyzer for
  that step); the contract builder uses `service:EventName`.
- The OCSF attribute names used for the proxy and CloudTrail formats have not been checked against the schema yet
  (tracked in `docs/PAPER_ALIGNMENT.md`).
- A hash chain alone cannot detect truncation or a full rewrite; that needs the anchor stored outside the log store.
- The watcher only alerts; it does not block.
