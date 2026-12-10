# Implementation Plan

Status: APPROVED 2026-12-07 with amendments P1–P5 (§7, applied; P5 added after Milestone 2) · Date: 2026-12-07 · Implements: [PRD.md](PRD.md), [TRD.md](TRD.md), [architecture.md](architecture.md)
Sizes are relative (S, M, L), not hours: no deadline was given. What *is* fixed is the calendar: real-path work is limited to 40 OpenRouter calls per UTC day (§3).

## 1. Milestones at a glance

Numbering matches the Phase 2 list; M8 and M9 are Phases 3 and 4. One milestone at a time; each is confirmed before the next starts.

```mermaid
flowchart LR
    M1["M1 Repo and environment<br/>spikes S8, S9"] --> M2["M2 Cloudflare setup<br/>spikes S1a, S2, S10a"]
    M2 --> M3["M3 Core logic, mock upstream,<br/>exact settings"]
    M3 --> M4a["M4a Proxy and hooks, mock mode<br/>spikes S3, S4"]
    M4a --> M4b["M4b Real path<br/>spikes S1b, S3 real, S5, S10b"]
    M4b --> M5["M5 Client scripts"]
    M5 --> M6["M6 Observability and report"]
    M6 --> M7["M7 Chaos and load harness"]
    M7 --> M8["M8 Proof runs, Phase 3"]
    M8 --> M9["M9 Documentation package, Phase 4"]
    M4a -.->|"S3 fails: stop the line"| W["Wrapper design amendment"]
```

| M | Phase 2 item | Goal | Size | Real quota calls |
|---|---|---|---|---|
| M1 | Repo setup | Repo, secrets hygiene, working LiteLLM and Ollama on this laptop | M | 0 |
| M2 | Cloudflare AI Gateway setup | Authenticated gateway with cache, rate limit, no stored keys; pass-through proven | M | ≈ 10 |
| M3 | Routing, caching, limits, budgets: exact settings | Tested pure logic, schema, mock upstream, one settings document | L | 0 |
| M4 | LiteLLM Proxy (OpenRouter → Ollama) | Configs, hooks, launcher; mock mode first, then real path | L | ≈ 16 |
| M5 | Connector and client scripts | Stdlib client and prompt set | S | ≈ 1 |
| M6 | Observability | `report.py`, Cloudflare dashboard filters, screenshot checklist | M | 0 |
| M7 | Test and chaos harness | X1–X10, L1–L4, results folders | L | ≈ 16 |
| M8 | Phase 3: prove it | Repeated runs, real numbers, screenshots, weaknesses | M | ≈ 42 |
| M9 | Phase 4: documentation package | README, runbook, incident write-up, case study | M | 0 |

`design-system.md` stays skipped: there is no UI.

## 2. Before M1: prerequisites

1. **Downloads (each approved by file, source and size):** `litellm[proxy]` and `pytest` via pip (size known after dependency resolution), the Ollama installer, the model `qwen2.5-coder:1.5b` (986 MB).
2. **Ollama location:** default is the user profile on C: (≥ 4 GB install; 11.3 GB free).
4. **Diagram check:** render the six Mermaid diagrams in a browser with Mermaid from a CDN, or preview them on GitHub or in VS Code.
5. **Accounts and keys.** Create the Cloudflare gateway and tokens and the OpenRouter key, and put them in `.env`. Key *names* come from `.env.example`.
6. **Git:** local `git init` only. Commits are made on request. Pushing, a remote and a licence are decided in M9.

## 3. Real-path quota and calendar

Cap 40 per UTC day, margin ≥ 10, so plan ≤ 30 per day. Failed attempts count. Approving this plan is not standing approval: every real-path session starts with its cost, what is left today, and a fresh approval. Every real call is entered in the **quota ledger** table in `docs/spikes.md` (date, milestone, calls, purpose, running total) until the plugin's `quota_state` exists (M4); after that the ledger is cross-checked against it.

| Window | Work | Estimated calls |
|---|---|---|
| Day R1 | M2: S1a ≈ 2, S2 ≈ 5 (includes an error-not-cached check), S10a ≈ 3 | ≈ 10 |
| Day R2 | M4b: S1b ≈ 1, S3 real subset ≈ 5, S5 ≈ 8, S10b ≈ 2; M5: one real request ≈ 1 | ≈ 17 |
| Day R3 | M7: X1 real ≤ 6, X9 real 10 | ≈ 16 |
| Days R4–R5 | M8: X9 real × 3 (30), X1 real × 2 (≤ 12) | ≈ 42 |

Total ≈ 85 real calls (estimate; the TRD's ≈ 21 for spikes became ≈ 26 by P2: error-cache check, S1 through LiteLLM, and the S10b degrade check). At ≤ 30 per day that is **at least 3 separate UTC days, and the plan allows for 5**. R1 and R2 may share a day (≈ 27); R4 and R5 are split to show day-to-day variation. If a day's quota is exhausted, real-path work stops until the next UTC day; mock work continues.

## 4. Milestones

Spike order follows TRD §11 as amended by P1 (§7): S1 is split into S1a (straight to Cloudflare, M2) and S1b (through LiteLLM, M4b), S10 into S10a (M2) and S10b (M4b), because the proxy does not exist until M4. Every milestone also meets the general definition of done (tests, syntax check, secret scan, docs updated). After a spike resolves a **[TEST S#]** tag, a short "spike amendments" list follows; the approved docs change only after it is approved.

### M1. Repo and environment (M)

**Tasks**
- `git init` (local); `.gitignore` (`.env`, `data/`, `.venv/`, raw results, `__pycache__/`, `*.db`); `.env.example` from architecture §8; folder skeleton; README skeleton (purpose, architecture, quick start, results sections to fill in Phase 4).
- `scripts/check_secrets.py` with a unit test, installed as a local pre-commit hook.
- `docs/spikes.md`: results log and quota ledger.
- Virtual environment; pinned `requirements.txt` (`litellm[proxy]`, `pytest`) after install.
- **S8:** LiteLLM starts on `127.0.0.1:4000` with a master key and no database; confirm the bind address and which outbound hosts it contacts while idle; run `Get-ExecutionPolicy -List` (report only, not changed).
- **S9:** install Ollama, pull the model, measure cold load, warm latency for 64 tokens, peak RAM, disk used.
- Pin the T1 and T2 model IDs from OpenRouter's live list (public models endpoint).
- Render the six Mermaid diagrams.

**Done**
- [ ] `git check-ignore .env data/x.db` ignores both; the pre-commit hook blocks a planted fake key.
- [ ] S8 recorded; proxy answers on loopback with the master key; not reachable on the LAN address.
- [ ] S9 numbers recorded; `POST http://127.0.0.1:11434/v1/chat/completions` returns a completion; ≥ 2 GB disk free after installs.
- [ ] Diagrams render; any syntax errors fixed.
- [ ] Pins, model IDs and disk figures in `docs/spikes.md`; first commit.

**Fallback:** S8 fails → `uv` Python 3.12 venv (a new download, to be approved); still failing → stop and review the wrapper options. S9 too slow or big → `qwen2.5-coder:0.5b` (398 MB) or another drive; if T3 is impossible, requirement 6 is dropped and said so.

### M2. Cloudflare AI Gateway setup (M)

**Tasks**
- Re-read the current dashboard and API docs; write `docs/setup-cloudflare.md` with exact clicks and values: the gateway named in `CF_GATEWAY_ID`, authentication on, a dedicated run token, cache on with TTL 3600 s, rate limit 15 per 60 s sliding, logging on, "Unified Billing for third-party providers" off, no provider keys, no credits, no card.
- `config/cloudflare_gateway.json` with the desired settings. `scripts/cf_setup.py` only for API calls verified against the docs that day; otherwise the dashboard steps are the method.
- **S1a:** one request straight to `…/{account}/{gateway}/openrouter` with `cf-aig-authorization`, trying both documented paths; read keys from the environment, never echo them.
- **S2:** identical request twice (MISS then HIT), header visibility, `cf-aig-skip-cache`, TTL, and an error response sent twice to see whether errors are cached.
- **S10a:** lower the limit to 2 per 60 s, trip it, check whether cache HITs count, restore 15 per 60 s. The dashboard changes are made by hand, using exact values.
- Billing check: no charges, no credits, Provider Keys tab empty, both Unified Billing switches off.

**Done**
- [x] Gateway settings match `cloudflare_gateway.json` (verified in the dashboard, 2026-12-07; the one difference is the Unified Billing toggle, see P5).
- [x] S1a, S2, S10a recorded with sanitized evidence (status codes and headers, short error texts); the working path, `/v1/chat/completions`, is written down (`docs/spikes.md`).
- [x] Limit restored to 15 per 60 s (re-read after a reload); quota ledger updated (15 of 40 on 2026-12-07); billing pages show $0 (as reported, not independently checked; `docs/spikes.md` §4).

**Fallback:** S1a fails on both paths → try the other documented endpoint forms; still failing → report it, then Cloudflare drops out and the project becomes LiteLLM + OpenRouter + Ollama with a local cache (TRD §11, PRD §8), claims adjusted. S2 header invisible → TRD §5 methods 2 and 3. S10a unproven → C2 marked "documented, not proven".

### M3. Core logic, mock upstream, exact settings (L)

**Tasks**
- `gateway/gateway_core.py`: `Settings`, `SlidingWindowLimiter`, `Breaker`, `QuotaGuard`, `BudgetGuard`, `classify`, `hyp_cost`, `RequestRecord`, `Store` (architecture §6). No `litellm` import.
- `gateway/schema.sql` from architecture §7.
- `mock_upstream/server.py`: `/t1` and `/t2` paths, `POST /__admin/fault` with modes `ok | 500 | 503 | 401 | 429 | hang | flaky | malformed | empty`, loopback only.
- `config/reference_price.json`: a named paid reference model, price per token, date and source from OpenRouter's public models list.
- `docs/settings.md`: **every exact setting** in one place (Cloudflare, LiteLLM, plugin parameters) with its source ([V] page or TRD section).
- Unit tests with a fake clock.

**Done**
- [x] Tests cover: limiter window edges, breaker state machine including probe, quota counting rule (HIT not counted, no-network failure not counted), budget overshoot by one, classifier table of TRD §4.2, cost maths, request validation (FR-10), schema load, `Store` writes, survives a closed DB and restores quota counters after a restart (NFR-5), no `litellm` import in core (149 tests; 17 deliberate breaks of the code were each caught).
- [x] Each mock fault mode verified with a stdlib client (`tests/test_mock_upstream.py`, plus one run of the server as a separate process).
- [x] `docs/settings.md` complete; every value traceable. The LiteLLM rows are intended values until M4 writes the YAML.
- [x] 0 quota calls (one unauthenticated read of OpenRouter's public models list).

**Fallback:** none needed; this milestone has no external dependency. If M2 is delayed by account setup, M3 can run first.

### M4. LiteLLM Proxy, hooks, launcher (L)

**M4a, mock mode (0 quota).**
- `gateway/config.yaml` (one file for both modes, amendment A3), `gateway/gateway_hooks.py`, `scripts/run_gateway.ps1 -Mode mock -RunId <id>`.
- **S3 first, and it is a stop-the-line check:** model rewrite to T3, 429 raised from the hook reaches the client, header reads, response headers, per-attempt events, clean JSON error, event order and late finalization, sibling import of `gateway_core`.
- **S4:** 500, 503, 401, 429, timeout, refused and an unparsable body each produce the expected tier (an empty-content 200 is a success to LiteLLM and a failure in the SLO, per TRD §4.2); single-deployment behavior with `disable_cooldowns`.
- Integration test: a healthy request, an invalid request (400, no upstream call) and X2, X4, X7 in mock mode.

**M4b, real path (≈ 16 calls).**
- No second config file (amendment A3): real mode is `run_gateway.ps1 -Mode real`; **S1b:** LiteLLM → Cloudflare `/openrouter`, with `cf-aig-authorization` via `extra_headers`.
- **S5:** does a 401 count; do T1 and T2 share the 50/day; does `GET /api/v1/key` use quota; what `cf-aig-max-attempts: 1` does; read the reset boundary (needs readings on both sides of 00:00 UTC, so it completes across days).
- **S3 real subset (≈ 5 calls):** `cf-aig-metadata` injection and its filter in the dashboard, `cf-aig-skip-cache`, `cf-aig-cache-status` and `X-RateLimit-Reset` visible through LiteLLM.
- **S10b (≈ 2 calls):** with the Cloudflare limit lowered to 2 per 60 s, send 3 requests through the gateway with distinct prompts (so the cache cannot mask the count, which S10a may not have settled) and without the 8-per-minute pacing: the third must get a 429 from Cloudflare and be served by T3; then restore 15 per 60 s.
- Resolve the counting rule and write it into `docs/settings.md`. *M4b: measured (OpenRouter's counter counts only HTTP 200s that are not cache HITs); amendment A10, approved 2026-12-07, makes the guard count the same way and reconcile with OpenRouter's counter at startup and every 10 counted calls.*

**Done**
- [ ] S3 (mock and real subset), S4, S1b, S5, S10b recorded in `docs/spikes.md` with PASS or FAIL; Cloudflare limit back at 15 per 60 s. *M4a: S3 (mock) and S4 PASS. M4b (2026-12-07): S3 real subset, S1b and S10b PASS; S5 PARTIAL, answered except the reset boundary, which needs one read of `/api/v1/key` after 00:05 UTC; the Cloudflare limit is back at 15 per 60 s, read back after a reload.*
- [x] One request returns 200 in mock and in real mode, with `x-gateway-*` headers and a row in the matching DB. *Mock: `tests/test_integration_mock.py`. Real (M4b): five requests, run ids `m4b-S1b`, `m4b-S3`, `m4b-S10b`, rows in `data/real.db`.*
- [x] Mock mode: breaker opens and later requests are routed around; quota guard trips at the configured cap and sends nothing upstream. (M4a: X4 and X7 integration tests)
- [x] Gateway listens on `127.0.0.1` only; master key required; `num_retries: 0`. (M4a, mock; the real launcher path differs only in its environment)
- [x] Spike amendments list reviewed. *M4a list (A1 to A8): approved and applied. M4b list (A9 to A11): approved ("Approve all", 2026-12-07) and applied; see `docs/spikes.md` section 5 for where and for the caveats (the A9 marker through LiteLLM is still **[TEST]**).*

**Fallback:** S3 fails → **stop and report**; the wrapper design (LiteLLM Router SDK inside a small stdlib/FastAPI server) is an architecture amendment that needs approval first. S4 gaps → explicit handling in the hook. S5 rule differs → adjust the counting rule; if needed lower the daily cap below 40. S10b unproven → C2 "documented, not proven" (TRD §11).

### M5. Client and connector scripts (S)

**Tasks:** `harness/client.py` (stdlib; one request or a paced stream; records status, headers, timings; sends `x-run-id`, `x-scenario`, `x-client-id`); `harness/prompts.jsonl` (synthetic, no personal data); a short usage section in the README.

**Done**
- [x] A single request works in mock and real mode, from a clean shell, using the venv interpreter path. *Mock (run id `m5-001`): 6 requests sent, 6 rows with the right `scenario`, `run_id`, `client_id` and mode `mock`, all served by T1; a wrong key got 401 and exit code 1. Real (run id `m5-real-001`, 18:49 UTC, n = 1): 200 in 4.1 s, T1 429 then served by T2, one row in `data/real.db` with mode `real`, OpenRouter's counter 13 to 14, usage fields all 0.*
- [x] Pacing option holds real requests to ≤ 8 per minute. *Real mode defaults to 8 and refuses a higher `--pace`; the pacer is unit-tested with a fake clock (7.5 s between starts at 8 per minute); a mock run at 30 per minute (n = 3 requests, 2 gaps) logged them 1.9 and 2.0 s apart, run id `m5-001`.*
- [x] Unit test for request building and timing parse. *`tests/test_harness_client.py`, 26 tests, including a round trip to a fake gateway and a check that the key and the prompt text never reach the output.*

**Fallback:** none; small and local.

### M6. Observability and report (M)

**Tasks**
- `scripts/report.py <run_id>`: SLO table of TRD §8 (success, availability, error rate before and after, p50/p95 by tier and cache state, hit rate and repeat hit rate, cost per 1,000 requests actual and hypothetical, failover time, quota efficiency, overhead), `n` and mode on every number, p95 only when n ≥ 20, reconciliation (rows versus requests sent), `summary.json` writer.
- Cloudflare dashboard: confirm that filtering by `run_id` metadata works; write `docs/screenshots.md`, the checklist of which dashboard views to capture and what each proves, with blur-the-account-id rules.
- Fixture DB with hand-computed answers.

**Done**
- [x] `report.py` reproduces the hand-computed fixture numbers exactly. *`tests/test_report.py`: a 26-row fixture whose answers are worked out in the test comments (counts and ratios exactly, floats to the 6 decimals the report rounds to); 6 deliberate breaks of the report code were each caught.*
- [x] A mock run produces `results/<run_id>/summary.json` labelled `mock`. *Run id `m6-mock-001`: T1 returns 500 for 40% of requests (seeded), client limit 25 per minute, 30 requests sent (25 served, 5 intentional rejects), rows reconciled with the client log. It is a demonstration of the report, not one of the TRD §10 scenarios (those are Milestone 7).*
- [x] Screenshot checklist complete; metadata filter verified in the dashboard (from M4b traffic). *Checklist written: `docs/screenshots.md`. Dashboard check (read-only, 2026-12-07, real runs): the Logs query builder filters on `request.metadata.run_id` (equals); entry counts were `m5-real-001` 2, `m4b-S3` 6, `m4b-S10b` 4, each equal to the report's `cloudflare_entries_expected` for that run. Not done: the `m4b-S1b` filter. No screenshot images were captured; the checklist rows stay "not captured".*

**Decided (2026-12-07, "Approve all"):** `docs/amendment-m6.md`, applied. B1 option (a): `policy_errors` and `log_errors` are saved per run in a `counters` table (schema version 2) and the report prints them; B2 and B3 added to TRD §8; B4 to B6 need no spec change.

**Fallback:** metadata filter not available → filter by time window and say so in the checklist.

### M7. Chaos and load harness (L)

**Tasks**
- `harness/faults.py` (set mock faults; restart the gateway per scenario with overrides; stop and start Ollama), `harness/scenarios.py` (X1–X10 with expected tier and pass/fail rules from TRD §10), `harness/load.py` (L1–L4), run-id and `results/<run_id>/run.json` (config hash, git commit, pinned model IDs, mode, `n`, date).
- X1 real: the harness sets `OPENROUTER_API_KEY` to a dummy value in the gateway's child process only; `.env` is never edited.
- Run all mock scenarios first; then real-path X1 (3 requests) and X9 (40 requests, paced) on the day's quota.
- X9 prompts carry a nonce derived from the run id (so NFR-6 determinism holds), because Cloudflare's cache (TTL 3600 s) would otherwise turn a later run's MISS into a HIT. L4 (cache across days) is the M8 repeats of X9; it needs no extra calls.
- The harness aborts a run if available RAM drops below 512 MB (NFR-4, amended from 1 GB: [amendment-m7.md](amendment-m7.md) C9) and records peak RAM.
- X5c, the manual adapter-off run, documented step by step; one manual click. It costs 0 quota: nothing leaves the machine.

**Progress (2026-12-07)**
- Built and unit-tested (318 passed, 15 skipped): `harness/faults.py`, `harness/scenarios.py` (X1 to X5, X7 to X10 in mock mode; X1r and X9 real), `harness/load.py` (L1 to L3), the launcher switch `-InvalidProviderKey`. The checks were mutation-tested. Spec gaps and decisions: [amendment-m7.md](amendment-m7.md) (approved and applied 2026-12-07).
- Mock runs that completed, all PASS (mock, `n` = requests sent): X1 `x1-mock-002` (30), X2 `x2-mock-002` (20), X2v `x2v-mock-001` (10), X2b `x2b-mock-001` (10), X3a `x3a-mock-001` (12), X3b `x3b-mock-002` (12), X4 `x4-mock-002` (30), X5a `x5a-mock-001` (10), X5b `x5b-mock-001` (10), X7 `x7-mock-001` (8), X8 `x8-mock-001` (8), X10 `x10-mock-001` (17; T1 served again 60.1 s after the fault was removed, `BREAKER_S` 60), L1 `l1-mock-002` (200: 10 warm-up discarded, 190 measured; client-reported gateway overhead p50 56 ms, p95 111 ms), L3 `l3off-mock-001` and `l3on-mock-001` (200 each: 60 of 200 requests failed with fallbacks off, 0 with them on). Runs from X1 to X10 other than X2, X2v and X3a used a mock T3 ([amendment-m7.md](amendment-m7.md) C10); each `run.json` says which.
- First-request failover times measured (mock): refused connection (X5a) 8,929 ms, blackhole (X5b) 41,441 ms, both hanging (X2b) 40,999 ms, one hanging tier (X2) about 20.2 s per request. A refused connection is not instant on this Windows host: both cloud tiers were tried before T3 served, so the 2 s fast-fail target (PRD §5) holds for a 500 (X2v, max 347 ms) but not for a refused port. Reported, not tuned.
- Stopped by the RAM floor, no verdict (never judged): `l1-mock-001` (793 MB at start) and `x2-mock-001` (776 MB after one request) at the then 1 GB floor; `x3b-mock-001` (207 MB) and `x1-mock-001` (457 MB) at 512 MB, with the real T3 model loaded. `x4-mock-001` was stopped by hand and left an empty folder.
- Real-path runs: X1r `x1r-real-001` PASS (real, n = 3: both cloud tiers answered 401 to the made-up key, T3 served, 2 later requests routed around, 0 counted calls). X9 `x9-real-001` FAIL (real, n = 40): T1 answered 429 on every attempt, T2 served the first 5 requests (MISS, no HIT possible), then T1 and T2 both timed out 4 times (20 s each), the path breaker opened and T3 served 35 requests; 0 of 10 prompts showed MISS then 3 HITs; the gateway counted 5 calls. X9 `x9-real-002` and `x9-real-003` (2026-12-08) NOT COMPLETED: T1 was still 429 on the first request, so each stopped after 1 request (a start condition added after the first run). After amendment C11 (X9 on the first tier that answers) X9 `x9-real-004` PASS (real, n = 40, served by T2 because T1 answered 429 every time): 10 of 10 prompts MISS then 3 HITs, 10 upstream calls (OpenRouter's counter 1 to 11), hit rate 0.75, HIT p50 950 ms against MISS p50 1,874 ms.
- L2 `l2-mock-002` PASS (mock, real T3 model, n = 60: 30 at concurrency 1, 30 at 2; all answered 200 by T3). Concurrency 1: p50 2,705 ms, p95 3,099 ms, 0.391 requests/s. Concurrency 2: p50 4,863 ms, p95 6,268 ms, 0.423 requests/s (8% more throughput, about twice the latency: the model is CPU-bound). Minimum available RAM 811 MB against the 512 MB floor. A first attempt, `l2-mock-001`, stopped at 496 MB, no verdict.
- X6 `x6-mock-001` PASS (mock T1 and T2 503, Ollama stopped on 2026-12-08, n = 5): all 5 requests answered 502 `gateway_unavailable`, none served; the first tried T1, T2 and T3, 4 were routed around; every request took about 4.9 s (the first 6.1 s) because a refused connection to `localhost:11434` is not instant on this Windows host, far inside the 100 s budget. Ollama was stopped and restarted by the assistant at the user's instruction.
- Billing check, 2026-12-08 (read-only, [spikes.md](spikes.md) §4): OpenRouter credits $0.00 with 0 transactions and no payment method, activity for the past month $0.00 over 31 requests (equal to the gateway's counts); Cloudflare shows Workers Free only, no payment method, no invoices, no billable usage. Actual spend $0.00. It is repeated at the end of M8.
- Further X9 attempts on 2026-12-08, real: `x9-real-005` NOT COMPLETED (T1 and T2 both 429 on request 8, T3 cold-loaded the model, available RAM fell to 6 MB, below the 512 MB floor; 8 of 40 sent, 7 counted calls) and `x9-real-006` FAIL (n = 40; T2 served 4, then T1 and T2 both timed out and the path breaker opened; 36 requests on T3; 4 counted calls). Details in [amendment-m7.md](amendment-m7.md) findings. `x9-real-007` NOT COMPLETED (a retry: same as 005, T1 and T2 both 429 on request 8, T3 cold load, available RAM fell to 265 MB; 8 of 40 sent, 7 counted calls). No fourth attempt was made: each failed attempt costs about 7 counted calls and only 1 of 5 X9 attempts on T2 passed. **Decided (2026-12-08, chosen: wait for tomorrow):** no more real-path calls on 2026-12-08 (counter 29 of 40). The X9 repeats resume on the next UTC day, after the first gateway start there reads OpenRouter's counter ("reconciled with OpenRouter: used=N", no completion spent) to confirm the reset; the pacing amendment was not proposed. If repeats keep failing, the M8 fallback applies: `x9-real-004` is reported as a single run, labelled so.
- **Correction, 2026-12-10:** `x9-real-005` and `-007` were stopped by the gateway's own Cloudflare limit (15 per 60 s), not by T2 (the failed entry matches a known error-2003 refusal): while T1 answers 429, X9's 8 requests a minute make 16 Cloudflare entries. [amendment-m7.md](amendment-m7.md) C12 paces real runs at 6 a minute (applied the same day, harness only). Real runs wait for free RAM (876 MB available at 10:13 UTC on 2026-12-10, too little for a gateway start; counter 0 of 40).
- Not run yet: X5c (needs a manual step, [manual-runs.md](manual-runs.md)). The gateway's counter read 20 (cap 40) for 2026-12-07 (OpenRouter's counter 20) and 29 for 2026-12-08 (OpenRouter's counter last read 11, before the attempts above; not re-read).

**Done**
- [ ] Each scenario runs from one documented command and writes its results folder.
- [ ] Every scenario has an explicit PASS or FAIL against its expected tier; failures are listed as findings, not fixed away.
- [x] Mock and real results are never mixed in one table. *Every run id, `run.json` and verdict carries its mode; mock and real runs have separate folders.*
- [x] Real quota used and cap compliance confirmed from `quota_state` and the ledger. *20 of 40 on 2026-12-07; OpenRouter's own counter read 20 (spikes.md ledger).*

**Fallback:** Ollama will not stop or restart cleanly from script → manual stop for X6, documented. A scenario cannot be automated → documented manual procedure with the same pass criteria.

### M8. Phase 3: prove it with real numbers (M)

**Progress (2026-12-08):** `scripts/results_table.py` (tested, `tests/test_results_table.py`) builds the results tables from the committed `verdict.json` and `summary.json` of every run: one row per run with `n`, verdict and the stored figures, mock and real in separate tables, failed checks listed as findings, stopped runs listed apart and never counted. It adds no number of its own. Real repeats, screenshots and the results document are not started. Open question for the repeats: `x9-real-004` (2026-12-08, PASS on T2) is the only passing X9; the plan's three runs would be it plus two more (20 counted calls, not 30), one today and one after the next UTC reset, labelled by day.

**Progress (2026-12-10):** the dashboard checklist is done ([screenshots.md](screenshots.md), eight cropped images), and real X9 runs are now paced at 6 a minute (C12). Later that day, with RAM free: `x1r-real-002` PASS (real, n = 3), and `x9-real-008` FAIL (real, n = 40: T1 came back for one prompt, 11 upstream calls instead of 10; [amendment-m7.md](amendment-m7.md)). The third repeat, `x9-real-009`, ran the same day and failed the same way (11 upstream calls); the counter for 2026-12-10 read 22 of 40. The runs are done.

**Tasks:** repeat X9 real on three runs, X1 real on two, and mock scenarios at full `n`, across Days R4–R5; collect failover time, error rate before and after, latency with and without cache, hit rate, tokens, spend (actual and hypothetical); execute `docs/screenshots.md` within 7 days of the runs (Cloudflare retention); billing-page check; a results document listing every number with `n`, mode and run id, plus every weakness and failed expectation.

**Done**
- [ ] Every number in the results document is generated by `report.py` from a stored run. *Not to the letter: a few figures come from the harness's `verdict.json` of the same runs (listed under "What is left" in `docs/results.md`).*
- [x] Screenshots taken, named by run id, account id blurred. *`docs/screenshots.md` maps each image to its run id ; account and gateway ids are cropped out rather than blurred.*
- [x] Weaknesses section is non-empty and honest (cold-start Ollama, small `n`, mock versus real gap, quota limits). *`docs/results.md`.*
- [x] Actual spend confirmed $0.00 on both billing pages. *Read 2026-12-10 after the last run ([spikes.md](spikes.md) §4).*

**Fallback:** quota short → fewer repeats, labelled "single run". Cloudflare retention lapsed before screenshots → regenerate with a small real-path run (≤ 10 calls).

### M9. Phase 4: documentation package (M)

**Tasks:** polished README (Mermaid diagrams, quick start, results); `docs/runbook.md` (operate and troubleshoot); `docs/incident-001.md` (one simulated outage, from real run data: timeline, detection, mitigation, lessons); `docs/case-study.md`; final secret scan; decisions on a remote, a licence and publishing.

**Progress (2026-12-10):** README, [runbook](runbook.md), [incident 001](incident-001.md) and [case study](case-study.md) written. Following the runbook found that `/health` called the cloud models outside the quota guard; fixed in `gateway/config.yaml` with an integration test. Publishing prep (2026-12-10): licence MIT and a history rewrite to change the commit email; tracked files, history and screenshots checked for personal details; a fresh clone passes the tests with the existing venv (a fresh `pip install` is not tested). History rewritten the same day; files unchanged, old hashes translated in [commit-map.md](commit-map.md). Pushed to a private repository the same day. Open: making it public (your choice).

**Done**
- [ ] Every number in every file traces to a run id; no claim without one. *2026-12-10: figures in the README, case study, incident 001 and results.md checked against stored runs, run databases and spikes; two sentences in results.md made more exact. Unticked because some figures come from spikes ([spikes.md](spikes.md)) and settings, not from `results/`. Not checked: the runbook's memory figures, settings.md.*
- [ ] Runbook steps executed once by following them literally. *Mock-mode steps and several error rows done on 2026-12-10; the set-up and real-mode steps were not run by hand.*
- [x] Secret scan clean over the whole history before anything is pushed. *2026-12-10: the scanner's rules over every added text line of 35 commits and their messages, 0 findings. Screenshots are not scanned: all eight were looked at again, and history shows each added once and only renamed unchanged. Rerun on the rewritten history before the push (38 commits): 0 findings. Repeat for later commits.*
- [x] Approval before anything leaves this machine. *2026-12-10: `main` pushed to the private repository `dangodaniel80-web/llm-gateway`. Making it public is not approved.*

**Fallback:** if time is short, see §6.

## 5. Fallback plan by risk

| Trigger | Fallback | Effect on claims |
|---|---|---|
| LiteLLM will not run (S8) | `uv` Python 3.12; then wrapper design; last resort an own stdlib proxy (needs approval) | Stack changes are stated in the README |
| Ollama too heavy or slow (S9) | 0.5b model, another drive, or drop T3 | Dropping T3 drops requirement 6 |
| Cloudflare pass-through fails (S1) | Direct OpenRouter, LiteLLM local cache, own log only | No Cloudflare screenshots or cache claims |
| Hooks cannot route or reject (S3) | Wrapper design, with approval | None if behavior is kept |
| OpenRouter limit semantics differ (S5) | Adjust counting rule; lower the cap | Documented in settings |
| Free models vanish or are throttled | Re-pin from the live list; if none usable, real-path stays on the one that works | `n` and tier mix change; stated |
| Free-tier terms change mid-project | Record in `docs/spikes.md`, propose an amendment | Dated in the results |
| Daily quota exhausted | Stop real-path until the next UTC day; continue mock work | Calendar slips, no claim changes |
| Disk falls under 2 GB free | Stop and report; clear caches or move Ollama models | None |
| Spend appears on any bill | Stop everything, find the cause, report it first | Project paused |

## 6. What to cut if time runs short

**Already outside the MVP (PRD §7):** streaming, Cloudflare Policies hard cap, Cloudflare dynamic-route fallback, second cloud provider, GraphQL export, Docker, CI.

**Then cut in this order:**

1. X5c, the manual adapter-off run (keep X5a and X5b). Loses the "real adapter off" evidence.
2. L2 at concurrency 2 (keep concurrency 1).
3. Budget guard C4 (keep the quota guard C3). FR-9 is MVP, so this needs an amendment: FR-9 and PRD US6's second bullet move to Later.
4. Extra dashboard screenshots beyond the essential three: cache hit rate, errors, requests filtered by `run_id`.
5. Multi-day repeats in M8 (single run, labelled as such).
6. Length of the case study.

**Never cut:** the zero-spend checks; the secret scan; the mock versus real labels; X1, X4 and X9 (outage, wrong key, cache); the report with `n` and run ids; the runbook; the weaknesses section.

## 7. Proposed amendments to approved docs

The plan deviates from, or fills a gap in, approved text in these places. P1 to P4 were approved on 2026-12-07 and are applied in TRD §4.2, §10, §11, §13 item 6 and architecture §10. P5 was approved on 2026-12-07 after Milestone 2 and is applied in TRD NFR-1 and §13 item 7, the PRD, architecture §8, §11 and §14, and this plan. Amendment M3 was approved on 2026-12-07 and is applied in TRD FR-10 and §13 item 8, architecture §6, §7, §10 and §14, and this plan.

| # | Doc | Change | Why |
|---|---|---|---|
| P1 | TRD §11 | Split S1 into S1a (direct to Cloudflare, M2) and S1b (through LiteLLM, M4b); split S10 into S10a (M2) and S10b (M4b); run in the order S8, S9, S1a, S2, S10a, S3, S4, S1b, S5, S10b | The proxy does not exist until M4; the split keeps every spike's pass rule |
| P2 | TRD §10 quota plan | Spike cost ≈ 21 → ≈ 26: S2 3 → 5 (error-not-cached check), S1 2 → 3, S10 3 → 5; plan-wide ≈ 85 real calls over ≥ 3 UTC days | The TRD cost left out checks that TRD §11 itself requires |
| P3 | TRD §10 X9 | Prompts carry a nonce derived from the run id | Cache entries live 3600 s, so a repeat run would count HITs from the previous run |
| P4 | TRD §10 and architecture mock modes | Add mock modes `malformed` (HTTP 200, unparsable body) and `empty` (HTTP 200, empty content) and a TRD §4.2 row "Malformed response": unparsable body is a tier failure, expected to fall back **[TEST S4]**; empty content is a success to LiteLLM and a failure in the SLO. TRD §10 lists "malformed body"; architecture listed only `ok, 500, 503, 401, 429, hang, flaky` | SLO success needs non-empty content, so the case must be defined and tested |
| P5 | TRD NFR-1; PRD US9 and the "Accidental charge" risk; architecture §8, §11; this plan (M2) | Replace "Cloudflare Require provider credentials (`byok_only`) on" with "no provider keys stored in the gateway, Unified Billing for third-party providers off, no credits" | The dashboard has no such toggle, and a request with no provider key was forwarded by Cloudflare and refused by OpenRouter (S1a, finding F6). The $0 guarantee rests on the absence of keys and credits. Proposal: `amendment-p5.md` |
