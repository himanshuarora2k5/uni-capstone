# Who works on what

This is a **suggested** split of the six of you into six lanes that mostly touch different files, so pull requests
rarely collide. Swap lanes however you like; keep one named owner per lane so every area has a person who knows it.

| Lane | Suggested owner | Owns (folders / files) | First pull request (small, new files only) |
|------|-----------------|------------------------|--------------------------------------------|
| Sandbox and recorder (paper 4.1, M1), and release manager | Himanshu Arora | `leastpriv/recorder/`, `cli.py`, `pipeline.py`, `docs/`, `.github/`, `CHANGELOG.md`, tags | Push v0.1.0, protect `main`, create issues (`docs/SETUP_GITHUB.md`) |
| Log engine and formats (4.2, M2) | Sanyam Bedi | `leastpriv/engine/`, `leastpriv/formats/`, E2 runner | New format file `nginx_access.json` + tests (check each OCSF attribute name on schema.ocsf.io and write down which ones you verified) |
| Integrity and provenance (4.3, M3) | Pranav Sudhir | `leastpriv/integrity/`, `experiments/e3_integrity.py` | `tests/test_integrity_random.py`: random tampering at random positions is always detected (fixed seed) |
| Contract generator and enforcer (4.4, M4) | Vansham | `leastpriv/contract/` | `leastpriv/contract/diff.py`: compare two contracts (added/removed domains and actions) + tests |
| Drift detection and dashboard (4.5, M5) | Gurpreet Singh | `leastpriv/watcher/`, `leastpriv/ui/` (the dashboard) | `leastpriv/watcher/metrics.py`: render a `DriftReport` as Prometheus text format + tests |
| AI layer and benchmarks (4.6, M6) | Rhythm Sharma | `samples/`, `leastpriv/demo/`, `experiments/e6_pilot.py`; the AI layer when it is built | Bigger CloudTrail sample (sqs, dynamodb, secretsmanager) + format tests; list what is missing for real IAM actions |

The lanes are the six member roles (M1 to M6) the team agreed while writing the paper; the paper section in the table describes that part. The order is not a ranking.

## First hour for everyone

1. Clone the repo, follow the Quick start in `README.md`: tests pass, `python -m leastpriv demo` runs.
2. Read `docs/ARCHITECTURE.md` (10 minutes). It is short on purpose.
3. Create a branch `feat/<lane>-<short-name>`, do your first pull request from the table above, ask a **different**
   member to review it, squash-merge when CI is green.
4. Add one line in **your lane's section** under `## [Unreleased]` in `CHANGELOG.md` (replace "(nothing yet)") in the same pull request.

## Rules that stop us breaking each other

- Do not push to `main`. Everything goes through a pull request with one approval from another member.
- Stay in your lane's folders. Need a change somewhere else? Open an issue or ask the owner; small fixes are fine if
  the owner reviews them.
- `cli.py`, `pipeline.py`, `README.md` and `CHANGELOG.md` are shared. Keep edits there short and rebase often.
- Never change the four shared data shapes in `docs/ARCHITECTURE.md` without telling everyone first.
- Every pull request needs tests. No test, no merge.

## Where the next releases need hands (after v0.3.0)

v0.3.0 already has the E2 runner, the local egress proxy and the web app, so those are not tasks any more.
Each person does the **starter** pull request in the table above first, then the follow-up below. Each item is also an
issue if you run `scripts/create_issues.sh`.

- **Sanyam**: follow-up: formats table in the web app's Log reader tab (`GET /api/formats` returns name, kind, description); OCSF `severity` mapping for the Apache level and an epoch `time`; check every OCSF name used by
  the proxy and CloudTrail formats on schema.ocsf.io and write down which ones you verified.
- **Pranav**: follow-up: Verify now button and log download on the web app's Evidence tab; chain `fsync` option; verify-on-resume; a `leastpriv anchor` helper (print/compare); one page on
  where the anchor should be stored outside the log store.
- **Rhythm**: follow-up: run 3 real open-source apps' own tests through `leastpriv proxy` and compare with a source scan (a real, independent result for the paper).
- **Vansham**: follow-up: contract download and reviewer-changes list in the web app; expose `contract diff A B` in the CLI; deterministic plain-text summary in `contract show`;
  pattern rules for domains (what `*` may and may not match).
- **Gurpreet**: follow-up: drift export and `/api/metrics` in the web app; `leastpriv watch --metrics-out FILE` using the metrics module from the starter PR; Grafana
  alert rule draft.
- **Himanshu**: recorder follow-ups (CloudTrail reader that filters records by identity and time window, from files first; extra proxy tests for odd requests: IPv6 hosts, ports, big bodies); hosting the web app, release notes and tags, the AWS account and budget alarm.
