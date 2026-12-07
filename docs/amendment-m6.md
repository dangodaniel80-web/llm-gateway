# Amendment M6 (2026-12-07): APPROVED and APPLIED (answer: "Approve all")

Where the Milestone 6 report differs from, or had to fill a gap in, the approved spec.

Applied in: B1 option (a): `gateway/schema.sql` (version 2, `counters` table), `Store` and the hooks in `gateway/`
(`count_policy_error`, `_policy_error`), `scripts/report.py` (`read_counters`, the "Errors the gateway absorbed" block and
`absorbed_errors` in `summary.json`), TRD §7, architecture §6 and §7, with tests; B2 and B3 TRD §8; B4 to B6 no spec change (as
proposed).

What B1 does not remove:
- `log_errors` cannot be saved at the moment the database fails to write. A count waits in memory and is added to the stored value
  in the transaction of the next successful write (and once more when the store closes). If the file stays unwritable until a
  hard kill, those counts are lost; the report then under-counts `log_errors` and says nothing about it.
- A file written before this change has no `counters` table, so the report says "not recorded" for it rather than printing 0. That
  covers every `m4b-*` run and `m5-real-001` in `data/real.db` (the saved `m6-mock-001` file too). The gateway adds the table on its
  next start: `CREATE TABLE IF NOT EXISTS` plus `PRAGMA user_version = 2`, no rows touched. Runs made after that start have counters.
- In real mode the run id comes from each request, so a failure before the request record exists (the pre-call hook itself
  breaking) is saved under the empty run id. The report prints that count on its own line, for the whole database.
- Counting is exercised by unit tests and one live mock run (run id `m6b-mock-001`, mock, n = 6, 0 upstream quota): the gateway
  created a fresh database at schema version 2 with the `counters` table, the 6 requests were served, and the report printed
  `policy_errors 0` and `log_errors 0` with rows reconciled against the client log. No hook failed in that run, so a nonzero count
  has been seen only in the unit tests, not in a live gateway.

| # | Spec text | What Milestone 6 built | Why | Proposed spec text or action |
|---|---|---|---|---|
| B1 | TRD §7: "`report` prints per-run: ... `policy_errors`, `log_errors`" (also NFR-5) | The report prints "Not recorded in the database: policy_errors, log_errors". `log_errors` is an in-memory counter on `Store`; no `policy_errors` counter exists in the code; neither is written to the database. A Windows stop is a hard kill, so a counter held only in memory cannot be flushed at exit | The report reads only the database (read-only, after the gateway has stopped), so it cannot see in-memory counters | Decide: **(a)** keep a small counters table (schema version 2) that the writer thread updates, add a `policy_errors` increment to each fail-open `except` in the hooks, and have the report print both (about 20 lines plus tests); or **(b)** change TRD §7 to say the two counters appear in the gateway log only, and drop them from the report. (a) keeps the NFR-5 claim measurable |
| B2 | TRD §8: "p50 / p95" without a percentile method | Nearest-rank percentiles: the smallest sample with at least that share of samples at or below it. p95 only from n = 20, otherwise the maximum marked "indicative" (as TRD §8 says) | Several methods exist and they differ at small n; one fixed, simple method is reproducible by hand (the fixture is worked out that way) | Add one sentence to TRD §8: "Percentiles are nearest-rank." |
| B3 | TRD §8 "Latency p50 / p95: `total_ms`, split by tier served, by cache `HIT` vs `MISS`, and warm vs cold T3" | The population is requests that were served (a tier is recorded and `total_ms` is set). Failed and rejected requests are not in a latency figure. HIT and MISS are taken over T1 and T2 requests only. The warm/cold split prints only when `t3_cold` is set, which is still NULL (A7), so T3 rows are pooled and the report says so | TRD §8 does not say which requests a latency covers; a 60 s failure and a 2 ms rejection are not latencies of an answer | Add to TRD §8: "Latency covers served requests." |
| B4 | TRD §8 intro: every value carries "n, run id, config hash, pinned model IDs, date" | `summary.json` carries n, run id, mode, first and last request time and the upstream model names that actually served each tier. It has no config hash; the hash, git commit and pinned model IDs belong to `results/<run_id>/run.json`, which Milestone 7 writes | `summary.json` is computed from the log; the run description is the harness's job | No spec change; Milestone 7 writes `run.json` and the case study cites both files |
| B5 | TRD §8 "Gateway overhead: L1 only" | With `--client-log` the report prints the client-reported `x-litellm-overhead-duration-ms` per scenario for any run, labelled "defined for L1 only". In the mock demo (`m6-mock-001`) the first request of a gateway process had 1,004 ms of overhead against a p50 of 36 ms | A warm-up effect (first request after start) would distort a small run | Milestone 7's L1 discards the first requests (the warm-up) and says how many; no spec change |
| B6 | TRD §7: "Cloudflare request count == T1+T2 attempts that reached the network ± sampling" | Real runs print "Cloudflare entries expected" (the T1/T2 attempts that reached the network, cache HITs included, since Cloudflare logs them); mock runs print n/a. Comparing it with the dashboard count is manual | The dashboard has no export that the standard library can read without a token | No spec change; the screenshot checklist item 1 says what to compare |
