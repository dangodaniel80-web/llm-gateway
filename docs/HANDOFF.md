# Handoff: Milestone 10 (monitoring and alerting)

Branch `feat/monitoring` (not pushed, not merged). Spec `docs/monitoring-spec.md`, plan `docs/monitoring-plan.md`.

## Done
- Monitoring built and committed (5 commits up to `d95eaca`); run `a1-mock-001` PASS 12 of 12.
- Step 1: docs match `verdict.json` (12 checks); "pop-up" means the notifier reported success; phone arrival not yet
  confirmed by the owner.

- Step 2: resolved times count from the end of each alert's own fault (`measure` in `harness/demo_alerts.py`,
  test `test_resolved_times_count_from_the_end_of_the_alerts_own_fault`, failed first); `a1-mock-001` intervals
  recomputed from its stored data (`intervals_note` in its `verdict.json`); bug and fix noted in `docs/results.md`.

- Step 3 (2026-12-14, after step 2): `pytest tests -q` 388 passed, 16 skipped; `promtool test rules` SUCCESS for
  `rules-real.test.yml` and `rules-demo.test.yml` (exit 0 each); `gateway/` unchanged.

- Step 4: `docs/demo-script.md`, a 2-minute recording script for run `a1-mock-002`.

## Next
1. Record the demo with `docs/demo-script.md`; enter the phone arrival times by hand.
2. Later: Grafana 13.3.3 is installed in git-ignored `tools\grafana` (SHA-256 matched, 2026-12-14); not yet started; check with
   `Test-Path tools\grafana\bin\grafana.exe`, then start with `-Grafana` and open http://127.0.0.1:3000/d/llm-gateway),
   the FailoverRateHigh alert, re-running the demo (`a1-mock-002`), pushing to GitHub.

## Resume
```powershell
git switch feat/monitoring
```
```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```
