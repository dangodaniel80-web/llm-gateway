# Handoff: Milestone 10 (monitoring and alerting)

Branch `feat/monitoring`, pushed to `origin/feat/monitoring`. Spec `docs/monitoring-spec.md`, plan `docs/monitoring-plan.md`.

## Rules for any agent continuing this work

- Read `AGENTS.md` (untracked, in repo root) before making changes.
- **Never edit** files under `gateway/`. The monitoring reads SQLite read-only; it never calls upstreams.
- **Never** open, print, log or commit `.env` or any key/token. Take names from `.env.example`.
- **Never** delete `data/real.db`.
- Use mock mode only (no real-path calls without the owner's approval).
- Every number in docs must come from a recorded run; do not invent figures.
- No co-author trailer on commits.
- Run the secret scan before every commit: `.\.venv\Scripts\python.exe scripts/check_secrets.py`
- After every step: run tests, update this file, commit, push `feat/monitoring`.

## Commit log (newest first)

| Hash | Summary |
|------|---------|
| `8201ca8` | Docs updated for a1-mock-003, phone times, PR to main |
| `ef034fa` | Final test suite: 389 passed, 16 skipped |
| `524bfaf` | Demo-script: Grafana not running during demo, separate dashboard step |
| `4ada9ed` | demo_alerts: notify/silent split, FailoverRateHigh silent in t1-hang |
| `27325a1` | FailoverRateHigh alert (both scales, promtool tests, runbook, silent route) |
| `6355d79` | Grafana dashboard verified, memory recorded, script bug fixed |
| `a7aef0b` | Note Grafana installed and checksum-verified |
| `72beded` | 2-minute demo recording script |
| `eca81cf` | Full test + promtool results in handoff |
| `9dd0a96` | Resolved-time fix (test failed first) |
| `3efb306` | Docs match verdict (12 checks, pop-up wording) |
| `d95eaca` | Monitoring spec, plan, amendment M10, incident 002 |
| `efbbef3` | Scenario A1 demo harness |
| `7ce7a9e` | Monitoring launcher, exporter, notifier, configs |
| `df1fbe4` | Caller errors out of availability |
| `209f712` | Telegram secret scan |

## Done

- Full monitoring stack: exporter, desktop notifier, Prometheus rules (real + demo), Alertmanager config
  (Telegram + pop-up), Grafana dashboard (9 panels), PowerShell launcher with install/start/stop/status.
- 13 alerts in both time scales: 6 SLO burn-rate, CloudTiersDown, ServingOnlyFromT3, QuotaNearCap,
  GatewayDown, ExporterDown, GatewayLogUnreadable, GatewayAbsorbedErrors, FailoverRateHigh (info, silent).
- Run `a1-mock-003` PASS 14 of 14 checks, 360 requests (headline run). Phone arrival confirmed from
  screen recording: all 10 Telegram notifications arrived within the same minute as the send.
  `a1-mock-002` stopped at 76 requests (incomplete, no verdict). `a1-mock-001` earlier run, 12/12 checks.
- Resolved-time bug found and fixed (test failed first); intervals recomputed.
- Docs: incident-002, demo-script, amendment-m10, monitoring-spec, monitoring-plan, results, runbook,
  architecture, README all updated.
- Grafana 13.3.3 installed (SHA-256 matched), dashboard verified via API (9 panels, datasource healthy),
  memory measured: 620 MB idle.
- Bug fixed in `scripts/run_monitoring.ps1`: Grafana data/logs/plugins directories were not created before
  start; also improved error reporting to show stdout when stderr is empty.
- demo_alerts.py: expectations split into notify (Telegram + pop-up) and silent (fires and resolves,
  no notification). FailoverRateHigh is silent in t1-hang. New check: "silent alerts sent no notification".
  10 unit tests pass (TDD: 4 failed first).
- Real-scale RED proven: removed FailoverRateHigh from rules-real.yml → promtool FAILED (expected at 1h30m,
  got nothing); restored → SUCCESS.
- demo-script.md: Grafana not running during the alert run (saves 620 MB), separate 30-second step afterwards.
- Final check: 389 pytest passed, 16 skipped; promtool SUCCESS for both rule files; secret scan PASS.

## Next step

Merge `feat/monitoring` into `main`.

## Resume commands

```powershell
git switch feat/monitoring
```
```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```
```powershell
# promtool
tools\prometheus\promtool.exe test rules monitoring/prometheus/tests/rules-demo.test.yml
tools\prometheus\promtool.exe test rules monitoring/prometheus/tests/rules-real.test.yml
```
```powershell
# secret scan
.\.venv\Scripts\python.exe scripts/check_secrets.py
```
```powershell
# start monitoring in mock mode (without Grafana)
.\scripts\run_monitoring.ps1 -Action start -RunId <id> -Timescale demo -GatewayPort 0 -NoTelegram
# with Grafana (adds ~620 MB)
.\scripts\run_monitoring.ps1 -Action start -RunId <id> -Timescale demo -GatewayPort 0 -Grafana -NoTelegram
```
