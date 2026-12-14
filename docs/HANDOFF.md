# Handoff: Milestone 10 (monitoring and alerting)

Branch `feat/monitoring` (not pushed, not merged). Spec `docs/monitoring-spec.md`, plan `docs/monitoring-plan.md`.

## Done
- Monitoring built and committed (5 commits up to `d95eaca`); run `a1-mock-001` PASS 12 of 12.
- Step 1: docs match `verdict.json` (12 checks); "pop-up" means the notifier reported success; phone arrival not yet
  confirmed by the owner.

## Next
1. Step 2: resolved times from each fault's own end (`harness/demo_alerts.py`), test, note in `docs/results.md`.
2. Step 3: full suite and promtool, result here.
3. Step 4: `docs/demo-script.md`.
4. Later: Grafana (an install was started on 2026-12-14 and may have finished in git-ignored `tools\grafana`; check with
   `Test-Path tools\grafana\bin\grafana.exe`, then start with `-Grafana` and open http://127.0.0.1:3000/d/llm-gateway),
   the FailoverRateHigh alert, re-running the demo (`a1-mock-002`), pushing to GitHub.

## Resume
```powershell
git switch feat/monitoring
```
```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```
