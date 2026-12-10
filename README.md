# LLM Gateway: failover, caching and cost controls on free tiers

A local gateway that gives one OpenAI-compatible endpoint in front of two free OpenRouter models and a local Ollama model. It fails over from cloud to local, caches repeated prompts, enforces rate limits and a daily quota, and writes one log row per request. Everything runs on free tiers, and every number published here comes from a recorded run.

**Status (2026-12-10):** planning is approved and Milestones 1 to 6 are done, except that the quota's exact reset time (spike S5) is not pinned. Milestone 7 (chaos and load harness) is run except X5c, which is done by hand. Milestone 8's runs are done: results, weaknesses and open points are in [docs/results.md](docs/results.md). The final write-up (Phase 4) is not started. The gateway runs in both modes: `.\scripts\run_gateway.ps1 -Mode mock -RunId <id>` and `-Mode real`.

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
| [docs/incident-001.md](docs/incident-001.md) | One simulated outage: timeline, detection, mitigation, lessons |
| [docs/amendment-m6.md](docs/amendment-m6.md) | Spec changes from Milestone 6 (approved and applied) |
| [docs/manual-runs.md](docs/manual-runs.md) | The two scenarios that need a manual step (X6, X5c) |
| [docs/results.md](docs/results.md) | Measured results so far (interim), with weaknesses; per-run tables in [docs/results-tables.md](docs/results-tables.md) |
| [docs/amendment-m7.md](docs/amendment-m7.md) | Spec changes from Milestone 7 (approved and applied) |

Licence: to be decided in Milestone 9.
