# Experiments

Runners that reproduce what the paper reports. Run from the repository root.

| Paper | Command | Needs | Status |
|-------|---------|-------|--------|
| E3 tamper detection (Table 3) | `python -m experiments.e3_integrity` | nothing | reproduces the paper's pattern; pinned by `tests/test_experiments.py` |
| E3 timing (Table 4) | `python -m experiments.e3_integrity --timing` | nothing; **run on the machine the paper names** | run on the team laptop (HP Pavilion 15-au111tx, Python 3.14.6) for the paper; re-run to refresh |
| E6 coverage pilot (Table 5) | `python -m experiments.e6_pilot [--recorder proxy]` | nothing | reproduces 25 / 50 / 50 / 100 percent with either recorder |
| E2 log normalisation | `python -m experiments.e2_formats --data loghub` | the six Loghub files in a `loghub/` folder (not committed, see below) | reproduces the paper: 100% on all three samples; pinned by a test whenever the files are present |
| E1, E4, E5 | not written | the AWS deployment | v0.4.0 to v0.6.0 |

Use `--json` for raw numbers. `--source FILE` makes E3 use the first N lines of a real log (for example the Linux sample)
instead of synthetic syslog-style lines.

E2 data: from https://github.com/logpai/loghub download `Linux_2k.log`, `OpenSSH_2k.log`, `Apache_2k.log` and the
matching `*_2k.log_structured.csv` (folders `Linux`, `OpenSSH`, `Apache`) into `loghub/`. The folder is in `.gitignore`.

All four runners use only the standard library and never contact a third-party server (E6 blocks the `.example`
lookups it records).
