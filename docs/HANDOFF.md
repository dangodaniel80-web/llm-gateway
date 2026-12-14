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
| (pending) | Grafana dashboard verified, memory recorded, script bug fixed |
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
- Run `a1-mock-001` PASS 12 of 12 checks, 360 requests.
- Resolved-time bug found and fixed (test failed first); intervals recomputed.
- Docs: incident-002, demo-script, amendment-m10, monitoring-spec, monitoring-plan, results, runbook,
  architecture, README all updated.
- Grafana 13.3.3 installed (SHA-256 matched), dashboard verified via API (9 panels, datasource healthy),
  memory measured: 620 MB idle.
- Bug fixed in `scripts/run_monitoring.ps1`: Grafana data/logs/plugins directories were not created before
  start; also improved error reporting to show stdout when stderr is empty.
- 388 tests pass, 16 skipped; promtool SUCCESS for both rule files; secret scan PASS.

## Next step

**Add the FailoverRateHigh alert** (info-level, routed to no receiver, both time scales):
1. Write failing promtool tests in `monitoring/prometheus/tests/rules-demo.test.yml` and `rules-real.test.yml`.
2. Run `promtool test rules` to confirm they fail.
3. Add the alert to `monitoring/prometheus/rules-demo.yml` and `rules-real.yml`.
4. Run `promtool test rules` to confirm they pass.
5. Add it to the Grafana dashboard (`monitoring/grafana/dashboards/gateway.json`) if appropriate.
6. Run the full test suite: `.\.venv\Scripts\python.exe -m pytest tests -q`
7. Update this file, commit, push.

After that:
- Run the full test suite + both promtool rule tests one more time, commit HANDOFF, push.
- The owner will record `a1-mock-002` themselves with `docs/demo-script.md` (phone must be in the shot).
- Do NOT run or record the demo.

## Resume commands

```powershell
git switch feat/monitoring
```
```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```
```powershell
# promtool (must be on PATH or use full path)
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
# with Grafana
.\scripts\run_monitoring.ps1 -Action start -RunId <id> -Timescale demo -GatewayPort 0 -Grafana -NoTelegram
```
