# LLM Gateway: failover, caching and cost controls on free tiers

A local gateway that gives one OpenAI-compatible endpoint in front of two free OpenRouter models and a local Ollama model. It fails over from cloud to local, caches repeated prompts, enforces rate limits and a daily quota, and writes one log row per request. Everything runs on free tiers, and every number published here comes from a recorded run.

## How it works

```mermaid
flowchart LR
    App[Your program] -->|OpenAI API| GW["LiteLLM Proxy and policy plugin<br/>127.0.0.1:4000"]
    GW -->|first, then second| CF["Cloudflare AI Gateway<br/>cache, logs, rate limit"]
    CF --> T1["T1: OpenRouter free model"]
    CF --> T2["T2: second free model"]
    GW -->|last resort| T3["T3: Ollama on this machine"]
    GW --> DB[("SQLite: one row per request,<br/>daily quota")]
```

- **Failover:** T1, then T2, then T3. A breaker skips a dead cloud path for 60 s.
- **Guards:** 30 requests a minute per client, 15 upstream calls a minute, 40 a day, a hypothetical budget, 256 tokens a reply. A guard that fails routes to T3.
- **Cache and logs:** Cloudflare caches repeated prompts; each request also gets a local row (never the prompt text).

Details: [docs/architecture.md](docs/architecture.md).

## Try it (mock mode, no quota)

After the one-time setup in [docs/runbook.md](docs/runbook.md), in PowerShell from the repo folder. Start the fake upstream and the gateway, each in its own shell (Ollama must be running for T3, or point T3 at a second mock as the runbook shows):

```powershell
.\.venv\Scripts\python.exe mock_upstream/server.py
```

```powershell
.\scripts\run_gateway.ps1 -Mode mock -RunId demo-001
```

Then send three requests from a third shell:

```powershell
.\.venv\Scripts\python.exe harness\client.py --mode mock --run-id demo-001 --n 3
```

Real mode, reports and troubleshooting are in the [runbook](docs/runbook.md). Chaos scenarios and load tests:

```powershell
.\.venv\Scripts\python.exe harness\scenarios.py --list
```

## Results

**mock** is a fake upstream on this machine; **real** is through Cloudflare to OpenRouter.

| What | Result | Mode, n | Run id |
|---|---|---|---|
| Errors with 30% of T1 requests failing, fallbacks off, then on | 60 of 200, then 0 of 200 | mock, 200 each | `l3off-mock-001`, `l3on-mock-001` |
| Gateway overhead | p50 56 ms, p95 111 ms | mock, 190 | `l1-mock-002` |
| Return to T1 after an outage ends | 60.1 s | mock, 17 | `x10-mock-001` |
| 10 prompts sent 4 times each | every repeat from cache, 10 upstream calls instead of 40 | real, 40 | `x9-real-004` |
| The same check, two later runs | **failed**: 11 upstream calls, because T1 came back mid-run | real, 40 each | `x9-real-008`, `x9-real-009` |
| Monitoring: fault to pop-up, T1 and T2 down / T1 hanging | 11.3 s / 56.5 s; 6 alerts fired (5 notified, 1 silent), all resolved; phone confirmed; 230.2 MB peak RAM | mock, 360 | `a1-mock-003` |

The cache check passed in one of five judged real runs. That, and everything else that fell short, is in [docs/results.md](docs/results.md).

## Status (2026-12-14)

Built and run, with monitoring and alerts (Milestone 10; `.\scripts\run_monitoring.ps1`, [runbook](docs/runbook.md) §7). Open: one manual scenario (X5c, network adapter off; [docs/manual-runs.md](docs/manual-runs.md)), the quota's exact reset time (spike S5), and the proposed change C13 ([docs/amendment-m7.md](docs/amendment-m7.md)). Licence: [MIT](LICENSE).

## Documents

| Document | Purpose |
|---|---|
| [docs/case-study.md](docs/case-study.md) | The problem, the design, what was measured and what went wrong |
| [docs/runbook.md](docs/runbook.md) | Set up, operate, troubleshoot |
| [docs/incident-001.md](docs/incident-001.md) | One simulated outage: timeline, detection, mitigation, lessons |
| [docs/incident-002.md](docs/incident-002.md) | The same outage, now detected: alert and notification times |
| [docs/monitoring-spec.md](docs/monitoring-spec.md), [docs/monitoring-plan.md](docs/monitoring-plan.md) | Monitoring and alerting: design, SLOs, build plan |
| [docs/results.md](docs/results.md) | Measured results with weaknesses; per-run tables in [docs/results-tables.md](docs/results-tables.md) |
| [docs/PRD.md](docs/PRD.md) | What and why |
| [docs/TRD.md](docs/TRD.md) | Requirements, failure handling, tests, spikes |
| [docs/architecture.md](docs/architecture.md) | Components, diagrams, schema, repo layout |
| [docs/implementation-plan.md](docs/implementation-plan.md) | Milestones, quota calendar, fallbacks |
| [docs/spikes.md](docs/spikes.md) | Live-test results and the quota ledger |
| [docs/settings.md](docs/settings.md) | Every exact setting, with its source and evidence tag |
| [docs/screenshots.md](docs/screenshots.md) | Dashboard screenshots and what each shows |
| [docs/amendment-m6.md](docs/amendment-m6.md), [docs/amendment-m7.md](docs/amendment-m7.md), [docs/amendment-m10.md](docs/amendment-m10.md) | Spec changes found while building |
