# Who works on what

This is a **suggested** split of the six of you into six lanes that mostly touch different files, so pull requests
rarely collide. Swap lanes however you like; keep one named owner per lane so every area has a person who knows it.

| Lane | Suggested owner | Owns (folders / files) | First pull request (small, new files only) |
|------|-----------------|------------------------|--------------------------------------------|
| Sandbox and recorder (paper 4.1, M1), and release manager | Himanshu Arora | `leastpriv/recorder/`, `cli.py`, `pipeline.py`, `docs/`, `.github/`, `CHANGELOG.md`, tags | Push v0.1.0, protect `main`, create issues (`docs/SETUP_GITHUB.md`) |
| Log engine and formats (4.2, M2) | Sanyam Bedi | `leastpriv/engine/`, `leastpriv/formats/`, E2 runner | New format file `nginx_access.json` + tests (check each OCSF attribute name on schema.ocsf.io and write down which ones you verified) |
| Integrity and provenance (4.3, M3) | Pranav Sudhir | `leastpriv/integrity/`, `experiments/e3_integrity.py`, `leastpriv/workspace.py` | `tests/test_integrity_random.py`: random tampering at random positions is always detected (fixed seed) |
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

## Releases after v0.4.0 and who does what

v0.2.0 to v0.4.0 (E2 runner, local egress proxy, web app, workspace mode) were pushed as release branches, one commit per step, each step
by the team member whose part of the project it is (`docs/PUSH_PLAN.txt`). The team's own work lands on top in two releases. Step by step, one card per person: `docs/TEAM_STEPS.txt`.
The whole plan by version: `docs/PUSH_PLAN.txt`. Each item is also an issue if you run `scripts/create_issues.sh`.

**v0.4.1 (everyone, small).** The starter pull request in the table above, then one small piece of your own (your card).

**v0.4.2 (stretch, only after your own v0.4.1 pull request is merged; one real piece each, built on the workspace mode).** Merge `main` before you open the pull request: `cli.py`
is shared and two people adding a command there will see a conflict (keep both). Anything not merged by the Monday freeze is future scope.
- **Sanyam**: OCSF `severity` mapping for the Apache level, and an epoch `time` (syslog has no year: decide, document, test).
- **Pranav**: `ChainedLog(path, fsync=True)` option (measure the cost with `python -m experiments.e3_integrity --timing`) and
  verify-on-resume; store the choice in the workspace config (`init --fsync`).
- **Rhythm**: run 3 real open-source apps' own tests with `leastpriv record` (one workspace per app) and compare the recorded
  destinations with a source scan: a real, independent result for the paper (see the issue for the protocol).
- **Vansham**: `leastpriv contract diff A B` using your diff module, and a deterministic plain-text summary in `contract show`;
  decide what `*` in a domain may match.
- **Gurpreet**: `leastpriv watch --metrics-out FILE` using your metrics module, and a Grafana alert rule draft.
- **Himanshu**: extra proxy tests for odd requests (IPv6 hosts, odd ports, big bodies), tags and release notes, the report and slides, hosting, the AWS account decision.

**Backlog (v0.5.0, only if there is time).** Web panels (formats table in the Log reader tab, evidence download and a Verify now
button, contract download and a reviewer-changes list, drift export and `/api/metrics`), container sandbox, CloudTrail reader by
identity and time window, a page on where the anchor should live, check every OCSF name on schema.ocsf.io.
