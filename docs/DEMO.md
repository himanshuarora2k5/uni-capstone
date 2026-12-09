# Demo script (about 5 minutes)

Run from a clean checkout of tag `v0.3.0`, venv active:

```bash
python -m leastpriv ui
```
The browser opens on http://127.0.0.1:8765. (If it does not, open that address.) Use a fresh tab, or press Reset.

## 0. Say what it is (30 seconds)

"This is a working slice of the system in our paper. It records what an application really does, turns that into a
contract a person approves, then watches or blocks anything outside the contract, and keeps the evidence in a log that
shows tampering. The AWS part is not built; here a local egress proxy plays the recorder's role. Everything you will
see is live, not a recording."

## 1. Record (1 minute)

- Click **Run its own tests**: one destination appears in the live feed. Click **Crawl every linked page**: a second one.
- Say: "The recorder was not told which services the app uses. The tests and the crawler simply never reach every route."
- Let the examiner pick: type any host in the box and click **Make the app contact it**, or type any program in the
  command box (for example `curl https://github.com`) and press Run. The destination shows up in the feed.
  Nothing leaves the machine; each request is recorded and refused.

## 2. Contract (45 seconds)

- Open the **Contract** tab and click **Draft contract**. Only what was seen is listed, with how many times.
- Let the examiner remove an entry they do not trust. Type your name and **Approve**. Open "The contract as a file".

## 3. Enforce (1 minute)

- Click **Start production: Alert only**, then **Simulate real users**. Two destinations nobody tested appear as drift.
- Switch to **Block** and click again: the same two are refused (red "blocked" rows).
- Say: "This is the paper's coverage problem, live: whatever the test traffic missed is what production surprises you with."

## 4. Evidence (1 minute)

- Open **Evidence**. Both checks are green.
- Click **Delete the last 3 entries**: the chain check still passes, the anchor check fails. Restore.
- Click **Rewrite history**: the chain check passes again because every hash was recomputed; the anchor check fails.
  Restore. Let the examiner choose the entry number for **Edit this entry**: the chain check names that entry.

## 5. Log reader (30 seconds)

- Open **Log reader**. Let the examiner paste any line from any log. If no format matches, it is kept unchanged (fallback).

## 6. What to say about what is NOT done (be upfront; it lands better)

- No AWS yet: no ECS Fargate sandbox, no real CloudTrail, no IAM role generation (v0.5, v0.6). The cloud actions in the app are simulated and labelled so.
- The proxy only sees programs that use proxy settings and tunnels HTTPS without reading it. It is a recorder and a local
  guard rail, not a security boundary. A container with no other route out is the next step (v0.4).
- The watcher alerts; blocking is the proxy's job. Prometheus and Grafana are planned (v0.7).

If the browser is a problem, the same flow runs in the terminal: `python -m leastpriv demo --recorder proxy`.

## The experiments (if asked for numbers)

```bash
python -m experiments.e3_integrity
python -m experiments.e6_pilot --recorder proxy
python -m experiments.e2_formats --data loghub     # needs the Loghub files, see experiments/README.md
```
E3 prints the tamper-detection table; E6 prints coverage 25%, 50%, 50%, 100%; E2 compares our reading of 6,000 real log
lines with the answer key from other researchers.

## Likely questions

- **"You wrote the tests, so of course they pass."** True, and we do not rely on them as evidence. They show the code
  behaves as designed. Evidence on data we did not write: E2 uses real Loghub logs with another group's answer key, and the
  command box and the log reader let you choose the input yourself.
- **Why a hash chain?** Each entry's hash covers the previous hash, so changing any entry breaks everything after it. It
  cannot see truncation or a full rewrite on its own, which is why the anchor lives outside the log store.
- **Can the application bypass the proxy?** Yes if it ignores proxy settings or uses raw sockets; that is why a container
  whose only route out is the proxy is the next release. Today it is a recorder and guard rail, not a boundary.
- **Is the contract trustworthy?** It is a draft from observed behaviour; a person approves it. Anything the tests never
  triggered is missing, which is exactly what the watcher and the block mode are for.
- **Does the hosted copy monitor my application?** No. It runs the built-in demo application only; monitoring a real
  application needs the proxy next to it, on your own machine or network.
- **How do we add a new log format?** Drop a JSON file into `leastpriv/formats/`; no code change.
- **What is each person doing next?** `docs/TASKS.md` and `docs/ROADMAP.md`.

## Manual walkthrough with the sample files (if asked "can I see the steps?")

```bash
python -m leastpriv ingest samples/shopapp/sandbox_proxy.log samples/shopapp/sandbox_cloudtrail.json --log sbx.chain.jsonl --anchor-out sbx.anchor
python -m leastpriv verify --log sbx.chain.jsonl --anchor-file sbx.anchor
python -m leastpriv contract generate --log sbx.chain.jsonl --app shopapp-mini -o contract.yaml
python -m leastpriv contract approve contract.yaml --by "Your Name"
python -m leastpriv ingest samples/shopapp/prod_proxy.log samples/shopapp/prod_cloudtrail.json --log prod.chain.jsonl
python -m leastpriv watch --contract contract.yaml --log prod.chain.jsonl
```
Delete the files this creates afterwards (`sbx.*`, `prod.*`, `contract.yaml`); `.gitignore` already hides the chain files.
