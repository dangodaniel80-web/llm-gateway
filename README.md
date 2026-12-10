# LLM Gateway: failover, caching and cost controls on free tiers

A local gateway that gives one OpenAI-compatible endpoint in front of two free OpenRouter models and a local Ollama model. It fails over from cloud to local, caches repeated prompts, enforces rate limits and a daily quota, and writes one log row per request. Everything runs on free tiers, and every number published here comes from a recorded run.

**Status (2026-12-07):** planning is approved; Milestones 1 (repo and environment), 2 (Cloudflare gateway and spikes S1a, S2, S10a) and 3 (core logic, mock upstream, [docs/settings.md](docs/settings.md)) are done; Milestone 4a (the proxy and hooks in mock mode, spikes S3 and S4) is done, and Milestone 4b (the real path: spikes S1b, S3 real subset, S10b) is done except one reading of spike S5 (the quota reset time, after 00:05 UTC). Milestone 5 (the request client, `harness/client.py`) is done: checked in mock mode and with one real request (run id `m5-real-001`). Milestone 6 (`scripts/report.py`, the SLO report and `results/<run_id>/summary.json`) is built and tested, and the Cloudflare dashboard filter on the `run_id` metadata works (counts matched the report for 3 real runs); the screenshots are not captured yet. The six spec changes it raised (B1 to B6) are approved and applied ([docs/amendment-m6.md](docs/amendment-m6.md)): the log database is now schema version 2, with a `counters` table that holds `policy_errors` and `log_errors` per run, and the report prints them. Milestone 7 (the chaos and load harness: `harness/scenarios.py` and `harness/load.py`) is built and tested; the mock runs so far and the points still open are in [docs/amendment-m7.md](docs/amendment-m7.md) and [docs/implementation-plan.md](docs/implementation-plan.md). The gateway runs in both modes: `.\scripts\run_gateway.ps1 -Mode mock -RunId <id>` and `-Mode real`. The only real-path results so far are the small spike runs (run ids `m4b-*`) in [docs/spikes.md](docs/spikes.md); no load or scenario has been run on the real path. This README is filled in during Phase 4.

## How it will work

Client → LiteLLM Proxy (`127.0.0.1:4000`) with a small policy plugin → T1 and T2 (OpenRouter `:free` models through Cloudflare AI Gateway) → T3 (Ollama on this machine). Details and diagrams: [docs/architecture.md](docs/architecture.md).

## Quick start

Setup and the full runbook are added as the milestones land ([docs/implementation-plan.md](docs/implementation-plan.md)). What runs today, from the repo folder in PowerShell, using the venv interpreter by path (no activation):

Mock mode costs no quota. Start the mock upstream and the gateway, each in its own shell:

```powershell
.\.venv\Scripts\python.exe mock_upstream/server.py
.\scripts\run_gateway.ps1 -Mode mock -RunId demo-001
```

Then send requests from a third shell with the client. It prints one JSON line per request (status, tier, failover reason, request id, client and gateway timings; never the key or the prompt text) and exits 1 if any request did not return 200:

```powershell
.\.venv\Scripts\python.exe harness\client.py --mode mock --run-id demo-001 --n 3
```

In mock mode `--run-id` must match the id the gateway was started with (the key is derived from it); in real mode it only tags the rows. Useful options: `--scenario`, `--client-id`, `--start` (first prompt), `--pace` (requests per minute), `--skip-cache`, `--out <file>` (also append the lines to a file). Prompts come from [harness/prompts.jsonl](harness/prompts.jsonl) (synthetic), and every request carries a short reference derived from the run id, so another run's cache entries cannot answer it.

Real mode spends the OpenRouter free-model quota (50 calls a day, 40 allowed here): start the gateway with `.\scripts\run_gateway.ps1 -Mode real`, then use `--mode real`. The client reads `LITELLM_MASTER_KEY` from the environment or `.env` and paces real requests at 8 per minute at most.

When a run is finished and the gateway has stopped, print its report and write `results/<run_id>/summary.json` (aggregates only, safe to commit). `--client-log` is the file the client wrote with `--out`; it lets the report check that every request sent has a row:

```powershell
.\.venv\Scripts\python.exe scripts\report.py demo-001 --client-log demo-001.jsonl
```

The report reads the database read-only (`data\mock-<run_id>.db` if it exists, else `data\real.db`), prints `n` with every figure, shows a p95 only from 20 samples (below that the maximum, marked indicative), and says whether the run was `mock` or `real`.

### Chaos scenarios and load tests

Each run starts its own mock upstream and gateway on free ports (so no breaker or counter carries over), sends its requests, waits until the log holds one row per request, stops everything, and judges the rows. A failed check is printed as FAIL and kept as a finding. Results go to `results/<run_id>/`: `run.json` (what ran), `verdict.json` (PASS or FAIL per check) and `summary.json` are committed; `client.jsonl` and `report.txt` are not. A run stops, with no verdict, when available RAM falls below 512 MB (NFR-4, amended). Mock runs cost no quota:

```powershell
.\.venv\Scripts\python.exe harness\scenarios.py --list
.\.venv\Scripts\python.exe harness\scenarios.py X7
.\.venv\Scripts\python.exe harness\load.py L1
```

The two real-path scenarios (X1r, X9) need `--allow-real`; `--list` shows how many upstream calls each counts against the daily quota.

## Results

None yet. Phase 3 produces them; each number will name its mode (`mock` or `real`), its sample size and its run id.

## Documents

| Document | Purpose |
|---|---|
| [docs/PRD.md](docs/PRD.md) | What and why |
| [docs/TRD.md](docs/TRD.md) | Requirements, failure handling, tests, spikes |
| [docs/architecture.md](docs/architecture.md) | Components, diagrams, schema, repo layout |
| [docs/implementation-plan.md](docs/implementation-plan.md) | Milestones, quota calendar, fallbacks |
| [docs/spikes.md](docs/spikes.md) | Live-test results and the quota ledger |
| [docs/settings.md](docs/settings.md) | Every exact setting, with its source and evidence tag |
| [docs/screenshots.md](docs/screenshots.md) | Which dashboard views to capture, what each proves, what to blur |
| [docs/amendment-m6.md](docs/amendment-m6.md) | Spec changes from Milestone 6 (approved and applied) |
| [docs/manual-runs.md](docs/manual-runs.md) | The two scenarios that need a manual step (X6, X5c) |
| [docs/results.md](docs/results.md) | Measured results so far (interim), with weaknesses; per-run tables in [docs/results-tables.md](docs/results-tables.md) |
| [docs/amendment-m7.md](docs/amendment-m7.md) | Spec changes from Milestone 7 (approved and applied) |

Licence: to be decided in Milestone 9.
