# Architecture

## Pipeline

```mermaid
flowchart LR
    R[Recorder<br/>raw events as text] --> E[Log engine<br/>registry + normaliser]
    E --> C[(Hash-chained log<br/>+ anchor)]
    C --> G[Contract generator]
    G --> Y[contract.yaml<br/>draft -> approved by a person]
    Y --> W[Watcher<br/>drift events]
    C --> W
    Y --> P[Egress proxy in enforce mode<br/>allowed domains pass, rest blocked]
    Y -.later.-> F[IAM role for cloud actions]
    W -.later.-> M[Prometheus / Grafana / dashboard]
```

Solid arrows exist in v0.2.0; dotted ones are later releases (`ROADMAP.md`). The recorder box is the local egress proxy (or the in-process audit hook); the enforcer for domains is the same proxy given an approved contract.

The rule that keeps releases stacking: **stages talk only through four plain data shapes** (below). A new release
adds a producer or consumer of these shapes; it does not reach into another stage's internals.

## The four shared shapes

1. **Raw event**: one string. A text line, or one compact JSON object (CloudTrail record).
2. **Record** (output of the log engine, input to everything after it):
   ```json
   {"format": "egress_proxy",
    "event": {"metadata": {"original_time": "..."}, "dst_endpoint": {"hostname": "images.shopapp.example", "port": 443}},
    "raw": "<the raw event, always kept>"}
   ```
   `event` is OCSF-shaped (nested attributes). `format` is the registry format that matched, or `fallback`.
3. **Chain entry** (one line of the log file, JSON Lines):
   `{"i": 7, "prev": "<hex>", "record": {...}, "hash": "<hex>"}` with `hash = SHA-256(prev || canonical_json(record))`,
   `prev` of entry 0 = 64 zeros. Canonical JSON = sorted keys, no spaces, UTF-8.
4. **Contract** (YAML, `version: 1`): `application`, `status` (`draft` or `approved`), `allowed_domains`,
   `allowed_actions`, plus `source` (which log head it was built from) and `evidence` (counts, not enforced).

What counts as a destination or a cloud action is defined once, in `leastpriv/observe.py`:
destination = `dst_endpoint.hostname`; cloud action = `api.service.name` + `:` + `api.operation`.

## Modules

| Folder / file             | Job                                                                    | Public entry points |
|---------------------------|------------------------------------------------------------------------|---------------------|
| `leastpriv/engine/`       | registry loading, normaliser, raw-event readers                        | `load_registry`, `Normaliser.normalise`, `iter_raw_events` |
| `leastpriv/formats/`      | one JSON file per format; **no code per format**                       | (data) |
| `leastpriv/integrity/`    | append-only chained log, anchor, verifier                              | `ChainedLog`, `verify`, `read_entries`, `write_anchor` |
| `leastpriv/recorder/`     | sources of raw events; `Recorder` protocol; one shared line writer     | `EgressProxy` (record / pass through / enforce), `AuditRecorder` (in-process hook) |
| `leastpriv/contract/`     | draft from records, YAML read/write, approval, pattern matching        | `generate`, `dump`, `load`, `Contract` |
| `leastpriv/watcher/`      | compare entries with a contract                                        | `check_entries` |
| `leastpriv/pipeline.py`   | `ingest()` glue used by the CLI, demo, experiments and tests           | `ingest`, `build_registry` |
| `leastpriv/cli.py`        | argparse front end, exit codes                                         | `main` |
| `leastpriv/workspace.py`  | the project folder (`.leastpriv`): evidence log, anchor, contract, runs; live appender; status | `Workspace`, `Appender` |
| `leastpriv/ui/`           | web app: playground sessions, and the Project tab over a workspace     | `make_server`, `serve` |
| `leastpriv/demo/`         | ShopApp-mini + traffic sources + the `demo` scenario                   | `run_demo` |
| `experiments/`            | runners that reproduce the paper's experiments                         | `e2_formats`, `e3_integrity`, `e6_pilot` |

## The workspace (v0.4.0)

`leastpriv init` creates a `.leastpriv/` folder in a project, like `git init`:

```text
config.json    application name, where the anchor is kept
chain.jsonl    the evidence log (hash chain)
anchor         latest chain head (give `init --anchor-dir` to keep it elsewhere)
contract.yaml  draft or approved contract
runs.jsonl     one line per record / enforce run
writer.lock    held while a command appends to the chain
```

- The command line is the only writer of `chain.jsonl`. `record` and `enforce` start the proxy with `on_event=appender.add`, so
  every connection is normalised, chained and anchored before the request is forwarded or refused. If the log cannot be written,
  the request is dropped: no evidence, no traffic.
- The web page reads the folder (status, events, once a second) and writes through two calls only, draft and approve, which are
  the same functions the commands use. That is why the page always reflects what the terminal did.
- Readers do not trust the log: `status` still shows a damaged log and says so, and `contract generate` refuses one that fails
  verification. A destination the proxy blocked is never drafted back into a contract.
- The Record, chain-entry and contract shapes are unchanged.

## Extension points (how to add things without touching existing code)

- **New log format**: add `leastpriv/formats/<name>.json` (see the docstring of `engine/registry.py`) and a test. Teams
  can also keep private formats in another folder and pass `--registry DIR`; a format with the same name overrides.
- **New recorder** (CloudTrail puller, container-network proxy): produce raw events as text in a registered format; the rest of
  the pipeline does not change. If the output shape is new, add a format file for it.
- **New consumer of the log** (enforcer, metrics exporter): read with `integrity.read_entries` **after** `verify`.
- **New contract field**: add it to `Contract` with a default so old contract files still load; bump `version` only for
  breaking changes.

## Compatibility promise inside 0.x

Within 0.x a release may add commands, formats, fields and modules. It must not silently change: the chain entry
shape or hash formula (old logs must keep verifying), the contract `version: 1` meaning, CLI command names and exit
codes, or the Record shape. A deliberate break needs a `BREAKING` line in `CHANGELOG.md` and a migration note.

## Known gaps in v0.1.0

- `metadata.original_time` is kept as the original text; no epoch `time` yet (syslog has no year).
- Apache `severity` holds the raw level (`notice`, `error`); mapping to OCSF's severity values is a v0.2 item.
- Re-opening a log continues its chain without re-verifying the old entries; no per-record `fsync`.
- OCSF attribute names for the proxy and CloudTrail formats are unchecked against `schema.ocsf.io`.
- CloudTrail `errorCode` (denied calls) is ignored.
