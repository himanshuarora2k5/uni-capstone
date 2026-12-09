# Paper vs repository: what is backed up, what is not

Written on the day v0.1.0 was assembled, against the current draft of the paper. Read this before showing the paper
and the code together. Nothing in the paper was changed because of it.

Update 2026-11-27: the E2 runner now exists and the E3 timing was taken on the team laptop; the two rows below say so.
Update 2026-11-28 (v0.2.0): the repository also has a local egress proxy that records and can enforce a contract, a local contract generator and a local drift watcher. The paper describes the AWS design of those components as "specified, not built", which stays true of the AWS design; per the supervisor, what is not built goes under future scope and moves into the main sections when it is.

| Paper statement (section) | Backed by this repo? | Action |
|---|---|---|
| Two prototypes: configuration-driven OCSF log normaliser; hash-chained log with optional anchor (1, 4.2, 4.3) | Yes: `leastpriv/engine/`, `leastpriv/integrity/`, with tests | none |
| "Prototype implemented for BSD syslog and the Apache error-log format; the proxy and CloudTrail formats are specified" (4.2) | The repo implements all four, from files. The paper understates. | Update the sentence when the team is ready |
| E3 detection results (Table 3 and Section 6.2: edits, deletions, swaps, insertions caught; truncation missed without an anchor; rewriting attacker missed without an anchor; all 10 caught with the anchor; position not named for the rewriting attacker) | Yes: `python -m experiments.e3_integrity` reproduces exactly this on a 1,000-record chain (4 of 5, 5 of 5, 0 of 5, 5 of 5; position named 4 of 4, 4 of 4, n/a, 0 of 4). A test pins it. The paper does not say which records fed the chain; the runner uses synthetic syslog-style lines by default and `--source Linux_2k.log` to use real lines. | none, but run it once with the real Linux sample before quoting |
| E3 timing, Table 4 (`[T1]` to `[T5]`, mean and range of five runs on one machine) | The runner exists: `python -m experiments.e3_integrity --timing`. The numbers must come from the machine the paper names. | Done on the HP Pavilion, Python 3.14.6, 2026-11-27: use that run's mean and range for Table 4. Do not use numbers from anywhere else |
| E6 pilot, Table 5 (coverage 25%, 50%, 50%, 100%) and the ShopApp-mini description (5.4, 6.3) | Yes: `python -m experiments.e6_pilot` reproduces it; a test pins it. Lookups of the `.example` names are blocked, so nothing leaves the machine. | none |
| E2 log normalisation on the three public Loghub samples: 100% field agreement, 2,000 lines each, all 2,000 Linux lines to the fallback when only Apache is registered, "adding the Apache format took 10 lines of configuration" (5.2, 6.1) | **Yes for the numbers, no for "10 lines".** `python -m experiments.e2_formats --data loghub` on the real files: 2,000 of 2,000 lines matched by a registered format, 100% field agreement and 100% whole-line agreement on Linux, OpenSSH and Apache; with only Apache registered, 2,000 of 2,000 Linux lines go to the fallback, 2,000 events are produced and 2,000 raw lines are preserved. The shipped `apache_error.json` is 12 lines long, not 10. | Change "10 lines" to "12 lines" in 6.1 |
| "The code and the format registry are available at [github link]" (5.1) | True once the repo is pushed and the link is filled in | fill the link |
| "The runs for E2, E3 and the pilot use only the Python standard library ... and contact no third-party servers" (5.1) | E3 and E6 yes. PyYAML is needed only for contract files, which those experiments do not use. | none |
| Sandbox, contract, enforcement, drift detection "specified, not built" (Front note, 4.1, 4.4, 4.5) | Still true for the real components (ECS Fargate sandbox, egress proxy, Access Analyzer, IAM role, enforcer, Prometheus, Grafana, dashboard). The repository has local versions of the recorder (proxy), contract generator and watcher. | The paper stays true; do not claim more than the roadmap says |

## Things the repo adds that the paper does not mention

- Formats for proxy lines and CloudTrail records use OCSF attribute names beyond the six the paper lists:
  `dst_endpoint.hostname`, `dst_endpoint.port`, `api.service.name`, `api.operation`, `actor.user.uid`, `cloud.region`.
  They have **not** been checked against `schema.ocsf.io`. Reference [15] is part of the paused reference fact-check.
- Apache `severity` keeps the raw level text, not OCSF's severity values.
- CloudTrail `eventName` is not always the IAM action name.

## Still paused

The reference-by-reference fact-check of the 18 references was paused to build this. Partial results (references 1, 3 and 7)
are noted in the working files, not here. Nothing in the paper has been changed from them yet.
