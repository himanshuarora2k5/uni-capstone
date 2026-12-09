# Changelog

Format: [Keep a Changelog](https://keepachangelog.com). Versions follow `docs/ROADMAP.md`.
Every pull request adds one line under **Unreleased**, in its own lane's section, replacing "(nothing yet)".
(Separate sections mean six people editing at once do not collide.)

## [Unreleased]

Every pull request adds one line here, in its own lane's section.

### engine

- (nothing yet)

### integrity

- (nothing yet)

### recorder

- (nothing yet)

### contract

- (nothing yet)

### watcher

- (nothing yet)

### benchmarks

- (nothing yet)

### release and docs

- (nothing yet)

## [0.4.0] - workspace mode: the terminal writes, the browser reads

### Added
- `leastpriv init [DIR] --application NAME [--anchor-dir PATH]` creates a workspace (a `.leastpriv` folder: evidence log,
  anchor, contract, run history), like `git init`. Commands find it from any sub-folder, or with `-C DIR`.
- `record -- CMD` and `enforce -- CMD` run a command through the proxy and add every connection to the evidence log as it
  happens (`EgressProxy(on_event=...)`). `enforce` needs an approved contract and logs `allowed` and `blocked` too.
- `status` (evidence check, destinations seen, contract, drift, last run; exit 1 on a finding) and `log [-n N] [-f]`.
- `verify`, `ingest`, `contract generate|approve|show` and `watch` use the workspace when their file arguments are left
  out; the explicit-file forms work as before. A draft never includes a destination the proxy blocked, and an approved
  contract is not replaced without `--force`.
- A writer lock (`writer.lock`): two commands cannot append to the same evidence log at once; drafting is refused while
  a record run is still writing.
- `leastpriv ui` shows the workspace in a new **Project** tab: live feed, evidence check, contract with draft and approve
  buttons, drift, run history. It finds the workspace from the current folder (or `--workspace DIR`; `--no-workspace` turns
  it off), is only served on a loopback address behind the Host check, and is read-only with `--demo-only`.
- `samples/demo_client.py`, a small program to try the workflow on; `docs/DEMO.md` now leads with the terminal-and-browser demo.
- Tests: workspace library, workspace commands, and the web API for a workspace (191 tests in all).

### Changed
- Later releases in the roadmap moved up by one: container sandbox v0.5, AWS sandbox v0.6, contract to enforcement v0.7,
  production watcher v0.8, dashboard v0.9, AI layer v0.10. The team releases v0.4.1 and v0.4.2 were added.
- `proxy` and the new `record` / `enforce` share their run-and-report code; `proxy` behaves as before.
- The page footer now says the playground tabs never connect out (the Project tab's `record --tunnel` can pass traffic through).

### Known limits
- By default the anchor sits next to the log, so someone who can edit the log can edit the anchor too; `init --anchor-dir`
  keeps it elsewhere.
- The writer lock uses `fcntl` (Linux, macOS) or `msvcrt` (Windows). CI runs on Linux only, so run the suite on Windows too.
- A crash between writing the log and writing the anchor makes `verify` report a mismatch; it errs on the side of alarm.

## [0.3.0] - web app and live demo

### Added
- `leastpriv ui`: a browser app over the real pipeline (standard library only, no build step). Tabs: Record (live feed of
  what the application reaches for, test/crawl/real-user traffic, any host, simulated cloud action, and run-a-command on
  your own computer with the recorder as its proxy), Contract (draft from the verified log, reviewer removes entries,
  approval by a named person), Enforce (alert-only or block; drift list), Evidence (hash-chain and anchor checks; edit,
  truncate or rewrite the log as an attacker and see which check catches it; restore), Log reader (paste any line).
- One sandbox per browser tab (at most 8 live); event limit per sandbox; the recorder never connects out.
- Hosting: `render.yaml` and `docs/DEPLOY.md` for a free Render web service (commands disabled when hosted).
- `EgressProxy.set_contract()` switches a running proxy between recording and enforcing.
- `docs/DEMO.md` rewritten around the web app.

### Changed
- Later releases in the roadmap moved up by one (container sandbox is now v0.4, AWS sandbox v0.5, and so on).

## [0.2.0] - evidence and a real local recorder

### Added
- Recorder: `EgressProxy`, a local HTTP/HTTPS proxy (standard library only). Programs that honour `HTTP_PROXY` /
  `HTTPS_PROXY` are recorded as `egress_proxy` lines (destination host and port; HTTPS is tunnelled, not decrypted).
  Modes: record with nothing leaving (default), record and pass through (`tunnel`), and enforce an approved contract
  (`allowed` passes, everything else gets 403 and is recorded as `blocked`). A draft contract is refused.
- CLI: `leastpriv proxy --application NAME [--out FILE] [--contract FILE] [--tunnel] [-- COMMAND]` runs a command through
  the proxy and prints what it connected to; `leastpriv demo --recorder proxy` runs the demo on real proxied requests
  and adds an enforcement step.
- E2 runner `experiments/e2_formats.py`: scores the registered formats against the Loghub Linux, OpenSSH and Apache ground
  truth (header fields) and checks that unmatched lines are kept; the test pins the paper's numbers whenever the files
  are present. `experiments/e6_pilot.py --recorder proxy` gives the same coverage as the audit hook.
- ShopApp-mini can send its outbound calls through a proxy (`ShopApp(proxy_url=...)`).

### Changed
- `AuditRecorder` and the proxy share one line writer (`recorder/lines.py`); output is unchanged.
- Local servers poll for shutdown every 50 ms, so the test suite runs in about 5 seconds.

### Limits (unchanged in spirit)
- The proxy sees only clients that use it. It is a recorder and a local guard rail, not a security boundary; the paper's
  design puts enforcement in the network (the AWS releases in docs/ROADMAP.md).

## [0.1.0] - walking skeleton

### Added
- Log engine: JSON format registry (one file per format, regex or JSON), normaliser with fallback that never drops an
  event and always keeps the raw text; formats `syslog_bsd`, `apache_error`, `egress_proxy`, `cloudtrail`.
- Integrity: append-only hash-chained log (`SHA-256(prev || canonical JSON)`), anchor file support, verifier that
  names the first bad entry; documented limits (truncation and full rewrite need the anchor).
- Contract: draft generator from a verified log, YAML file with `draft` / `approved` status and reviewer name, pattern
  matching with `*`, rejection of match-everything patterns.
- Watcher: alert-only drift detection for destinations and cloud actions; refuses a log that fails verification.
- Recorder: in-process stand-in (Python audit hook on DNS lookups) that writes the `egress_proxy` line format.
- CLI: `formats`, `ingest`, `verify`, `contract generate|approve|show`, `watch`, `demo`.
- ShopApp-mini sample application and three traffic sources.
- Experiments: `e3_integrity` (tamper detection and timing) and `e6_pilot` (coverage), with tests that pin the
  behaviour described in the paper.
- Docs, CI, issue/PR templates, team task split.
