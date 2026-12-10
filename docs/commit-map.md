# Commit hashes in run records

Each `results/<run_id>/run.json` records the commit its run started from. The git history was rewritten after those
runs (commit email and wording), so those hashes are not in this repository. Dates, author names and subjects are
unchanged. `gateway/config.yaml` in each of these commits is the file the run hashed, so `config_hash` is checked
against the commit, not the current file. This table translates the hashes.

| In `run.json` | In this repository | Subject | Runs |
|---|---|---|---|
| `6ce07046121d` | `9e78182b7b52` | feat(scripts): SLO report, error counters and dashboard check (M6, B1-B6) | 24 |
| `0dcc100c50ac` | `2b61cbffb99c` | test(harness): M7 run results and tracked run.json and verdict.json | 1 |
| `0194d9e95d12` | `e241c1406041` | docs(docs): S5 reset reading, X9 not completed on a second day, proposal C11 | 1 |
| `2974a41d8c43` | `b6f78f1c335d` | test(harness): X9 run x9-real-004 (real, PASS on T2) | 1 |
| `c3dea40ead55` | `4922b6ebe57b` | feat(scripts): results_table.py builds the M8 tables from stored runs | 2 |
| `f08e4ce42869` | `c95919b005ab` | docs(docs): X9 attempts 005 and 006 recorded as findings | 1 |
| `9046aa4e63a1` | `a7c9cba41295` | docs(docs): name the crops by run id, tag one inference | 2 |
| `983a28ae8025` | `0fe539a8f236` | feat(scripts): report token totals, with the cache-HIT share | 1 |
