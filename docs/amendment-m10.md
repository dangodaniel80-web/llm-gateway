# Amendment M10 (2026-12-14): APPROVED and APPLIED (answer: "Approve as written", with [monitoring-spec.md](monitoring-spec.md))

Applied in: PRD non-goals, TRD §8 (availability) and NFR-7, architecture §1, §2, §9, §11, §12, `scripts/report.py`.

Milestone 10 adds monitoring and alerting beside the gateway ([monitoring-spec.md](monitoring-spec.md), plan
[monitoring-plan.md](monitoring-plan.md)). The gateway itself is unchanged: `gateway/` has no edit. These are the approved
texts the milestone had to change.

| # | Approved text | Change | Why |
|---|---|---|---|
| M10-1 | PRD non-goals: "No dashboard or UI of our own. Cloudflare's dashboard plus our own SQLite log and scripts are the observability surface." | No UI for the gateway itself. Observability: Cloudflare's dashboard, the SQLite log and scripts, and the Milestone 10 monitoring (Prometheus, Alertmanager, an optional local Grafana dashboard) | The owner asked for alerts and a dashboard |
| M10-2 | TRD §8 availability: `successes / (requests − intentional_rejects)` | `successes / (requests − intentional_rejects − caller_errors)`; a caller error is `error_class` = `caller` (400, 413, 422). `report.py` follows and prints both counts | The owner's SLO definition: the gateway is not to blame for a malformed request. No committed `summary.json` holds a caller error, so no published number changes |
| M10-3 | TRD NFR-7 and architecture D10: third-party Python packages limited to `litellm[proxy]` and `pytest` | Adds `prometheus-client==0.26.0`, used by `monitoring/exporter.py` only. The gateway, harness, mock upstream and report stay as they were | The owner named it for the exporter |
| M10-4 | Architecture §1, §2, §9, §11, §12 | The monitoring's diagram, components, ports, layout and decisions D18 to D23 | New components |

What did not change: every gateway setting, limit and timeout; the gateway's files; how runs are judged.
