# Monitoring and alerting: design (Milestone 10)

Status: **APPROVED 2026-12-14** by the owner, as written, including amendment M10 and the TRD §8 availability change.
Evidence tags as in the TRD: **[V]** read in official docs or seen in this project's runs, **[INF]** inferred, **[TEST]** to be
proven while building. Decisions the owner made are marked **(owner)**; decisions left to the builder and made here are
marked **(builder's call)** and collected in §20.

## 1. Why

The case study lists "no alerting" as a limit, and incident-001 ends with "Nobody would have known without reading the log."
This milestone closes that gap: when the gateway fails or slows down, a message reaches the laptop and the phone within
minutes, and a "resolved" message follows when it recovers. It must be easy to explain, start with one command, and be shown
end to end in mock mode: break T1, get an alert on both devices, recover, get "resolved".

## 2. What you will see

```powershell
.\scripts\run_monitoring.ps1 -Action start -RunId a1-mock-001 -Timescale demo
```

- A Windows pop-up and a Telegram message for every alert that starts and every alert that ends, with its severity, one
  line saying what is wrong, and a link to the matching section of the runbook.
- Optionally (`-Grafana`), a dashboard at `http://127.0.0.1:3000`: SLO status, error budget left, which tier answers,
  latency, failovers, breaker state, quota used today.
- `-Action status` lists what runs, whether it is ready, how much RAM each part uses, and the alerts firing now.
- `-Action stop` stops only what the script started.

## 3. Goals, non-goals, anti-goals

**Goals**
- Three SLOs with written reasons (§8), and fast and slow burn-rate alerts on them, in a realistic and a demo time scale.
- The alerts of §9, delivered to Telegram and a desktop pop-up, with "resolved" messages and duplicates grouped.
- A measured end-to-end demo in mock mode (§16), published with its run id, failures included.

**Non-goals**
- Changing what the gateway does. `gateway_core.py`, `gateway_hooks.py`, `config.yaml` and `schema.sql` stay as they are
  **(owner)**.
- Monitoring Cloudflare or OpenRouter directly, or reading Cloudflare's logs.
- High availability of the monitoring itself, or alerting from another machine.
- A real-mode demo. Real mode is supported by the same commands, but the demo and its numbers are mock only **(owner)**.

**Anti-goals** (it fails even if it technically works, if any of these happens)
- It makes an upstream call or spends quota. The monitoring never calls OpenRouter, Cloudflare or any model **(owner)**.
- It writes to a gateway database. Every read uses `file:<path>?mode=ro`, as the runbook does **(owner)**.
- A token or chat id lands in a committed file, a command line, a log the scanner does not block, or a screenshot.
- It pushes the machine under the RAM floor during the demo (NFR-4, 512 MB available).

## 4. Constraints

- **(owner)** No Docker. Native Windows builds of Prometheus, Alertmanager and Grafana, pinned, checked against a SHA-256
  committed here, downloaded into a git-ignored folder. Binaries are never committed. Grafana starts only when asked.
- **(owner)** One PowerShell 5.1 script (no `&&`) starts, stops and checks the stack, in the style of `run_gateway.ps1`.
- Every listener binds `127.0.0.1`. Alertmanager's cluster port is switched off (it would otherwise listen on all
  interfaces) **[INF]**.
- The machine on 2026-12-14: 8 GB RAM with 1.6 GB available at the time of writing; **5.8 GB free on C:**.
- `Agents.md` rules: standard library first, a new dependency needs approval (§18), secrets only in `.env`, no number
  without a recorded run.

## 5. Approaches considered

| Approach | Verdict |
|---|---|
| **Exporter reads the SQLite log read-only; Prometheus evaluates SLO rules; Alertmanager notifies; Grafana optional (owner)** | **Chosen.** Gateway untouched; rules are unit-testable with `promtool test rules`; standard tools a reader recognises |
| LiteLLM's own Prometheus metrics | Rejected: needs a change to the gateway's config and process, which decision 1 rules out, and it would not know the plugin's tiers, breakers or quota |
| Grafana alerting instead of Alertmanager | Rejected: Grafana would have to run all the time (it is the heaviest part) and its alert rules cannot be unit-tested with `promtool` |
| A Python watcher that sends Telegram messages itself | Rejected: no SLO maths, no grouping, no "resolved", nothing a reader recognises; reinvents Alertmanager |
| Docker Compose | Ruled out by the owner: not installed, and RAM is tight |

## 6. Architecture

```mermaid
flowchart LR
    subgraph LAPTOP["Windows laptop, every port on 127.0.0.1"]
        GW["Gateway :4000<br/>unchanged"] -->|"one row per request"| DB[("SQLite<br/>real.db or mock-RUNID.db")]
        EX["Exporter :9108<br/>monitoring/exporter.py"] -->|"read-only"| DB
        EX -.->|"GET /health/liveliness"| GW
        PR["Prometheus :9090<br/>SLO and alert rules"] -->|"scrape"| EX
        PR -->|"firing and resolved"| AM["Alertmanager :9093"]
        AM -->|"webhook"| NT["Desktop notifier :9109<br/>monitoring/desktop_notifier.py"]
        NT --> POP["Windows pop-up"]
        GF["Grafana :3000<br/>optional"] -->|"queries"| PR
    end
    AM -->|"Telegram Bot API, HTTPS"| TG["Telegram"] --> PH["Phone"]
```

| Component | Job | Technology | Port | Files |
|---|---|---|---|---|
| Exporter | Turn new log rows into metrics; report its own health and the gateway's liveness | Python + `prometheus_client` | 9108 | `monitoring/exporter.py` |
| Prometheus | Scrape, store 31 days, evaluate recording and alert rules | Prometheus 3.13.7 (LTS) | 9090 | `monitoring/prometheus/` |
| Alertmanager | Group, route, send firing and resolved notifications | Alertmanager 0.35.1 | 9093 | `monitoring/alertmanager/` |
| Desktop notifier | Receive Alertmanager's webhook and show a Windows pop-up | Python standard library + Windows' own toast API | 9109 | `monitoring/desktop_notifier.py` |
| Grafana (optional) | Dashboard provisioned from a JSON file | Grafana OSS 13.3.3 | 3000 | `monitoring/grafana/` |
| Launcher | install, start, stop, status | PowerShell 5.1 | n/a | `scripts/run_monitoring.ps1` |

Port 9100 and 9101 stay free for the mock upstreams. **(builder's call: the port numbers)**

## 7. The exporter

### 7.1 Reading the log

- Started with the database the gateway writes for that run, derived the way the launcher derives it **(owner)**:
  `-RunId <id>` means `data\mock-<id>.db`, `-Real` means `data\real.db`. The path is opened as `file:<path>?mode=ro` only.
  The harness already reads a live WAL database this way while the gateway writes (`faults.count_rows`) **[V]**.
- On each scrape it reads the rows added since the last one (`rowid` greater than the last seen; one writer thread
  inserts them in order **[INF]**), today's `quota_state` row (UTC day) and the `counters` table.
- Counters are rebuilt from the whole log when the exporter starts, so a restart neither loses nor double-counts anything,
  and Prometheus sees the same totals as before **(builder's call)**.
- A database that does not exist yet (the gateway has not started) is not an error: `gateway_log_present` is 0 and the
  exporter keeps trying. A read that fails keeps the last values and increments a read-error counter.
- Each request is classified for the SLOs in one Python function (§8), unit-tested, so PromQL only divides counters
  **(builder's call)**.

### 7.2 Metrics

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `gateway_requests_total` | counter | `tier_served`, `success`, `error_class`, `route_reason`, `cache_status` | Every logged request. A null becomes `none` |
| `gateway_slo_events_total` | counter | `slo` (availability, latency, degraded), `result` (good, bad) | The SLO events of §8 |
| `gateway_request_duration_seconds` | histogram | `tier_served` | `total_ms` of served requests. Buckets 0.1, 0.25, 0.5, 1, 2, 3, **5**, 8, 10, 15, 20, 30, 60, 120 s |
| `gateway_failovers_total` | counter | `tier_served` | Served requests whose first attempt failed (`first_attempt_ok` = 0) |
| `gateway_failover_duration_seconds` | histogram | none | `failover_ms` of those requests |
| `gateway_breaker_state` | gauge | `breaker` (path, account), `state` (closed, open, half_open) | 1 for the state in the newest row that has a `breaker_state` (rejected requests have none), else 0 |
| `gateway_last_row_timestamp_seconds` | gauge | none | `ts_utc` of the newest row |
| `gateway_quota_used_today` | gauge | none | `quota_state.upstream_calls` for today (UTC) |
| `gateway_quota_daily_cap` | gauge | none | The cap the gateway runs with, passed in (§12) |
| `gateway_hyp_spend_usd_today` | gauge | none | `quota_state.hyp_spend_usd` for today |
| `gateway_cost_hyp_usd_total` | counter | none | Sum of `cost_hyp_usd` |
| `gateway_absorbed_errors_total` | counter | `name` (log_errors, policy_errors) | The gateway's own `counters` table, all runs in the file |

### 7.3 Health

| Metric | Meaning |
|---|---|
| `up{job="gateway_exporter"}` | Written by Prometheus: 0 when the exporter cannot be scraped |
| `gateway_up` | 1 if `GET http://127.0.0.1:<port>/health/liveliness` answered within 1 s, else 0. This endpoint calls no model: the mock runs' exact upstream counts were unchanged by the harness polling it **[V]**. `-GatewayPort 0` turns the probe off (harness runs use a random port) |
| `gateway_seen_up` | 1 once the gateway has answered the probe since the exporter started. A gateway that has not started yet is not "down" |
| `gateway_log_present` | 1 if the database file exists |
| `gateway_exporter_read_errors_total` | Reads that failed |
| `gateway_exporter_last_read_timestamp_seconds` | Time of the last successful read |
| `gateway_exporter_rows_read_total` | Rows read since start |
| `gateway_exporter_info` | Labels `db` (file name only, never the full path), `mode`, `run_id`, `daily_cap` |

**Limit, stated plainly:** from the database alone, a quiet gateway and a gateway that stopped writing look the same. The
liveness probe shows a gateway that is down; `gateway_absorbed_errors_total` shows writes the gateway itself counted as
failed; the newest-row age is on the dashboard. There is no alert on silence alone, because silence is normal when nobody
sends requests **(builder's call)**.

## 8. SLOs

**Eligible requests** (all three SLOs): every logged request except intentional rejects (`intentional_reject` = 1, the
client rate limit) and caller errors (`error_class` = `caller`: 400, 413, 422) **(owner)**. Requests refused by LiteLLM's
master-key check (401) are never logged, so they are invisible here (architecture §3, known gap).

**Conflict with the approved TRD (approved 2026-12-14).** TRD §8 defined availability as `successes / (requests −
intentional_rejects)`, so a caller error counted as a failure there and in `report.py`. Amendment M10 (§17): TRD §8 takes
the owner's definition and `report.py` follows it, so the dashboard and `summary.json` agree. No committed
`summary.json` contains a caller error **[V]** (searched 2026-12-14), so no published number changes.

| SLO | Good event | Bad event | Target, 30 days | Budget |
|---|---|---|---|---|
| Availability **(owner: definition)** | eligible request with `success` = 1 (HTTP 200 and non-empty content) | eligible request with `success` = 0 | **99.0%** | 1% |
| Latency **(owner: definition)** | successful eligible request with `total_ms` ≤ 5,000 | successful eligible request slower than 5,000 ms | **95%** | 5% |
| Degraded service **(owner: definition)** | eligible request served by T1 or T2 and not routed around | eligible request served by T3, or routed around | **90%** | 10% |

A request that no tier served and that was not routed around (all tiers failed) is neither good nor bad for degraded
service: it is an availability failure and is counted there **(builder's call)**.

All three numbers are **(builder's call)**, from the measured results in [results.md](results.md):

- **Availability 99%.** With fallbacks on, 0 of 200 requests failed while T1 failed 30% of the time (`l3on-mock-001`); the
  three judged real cache runs answered 40 of 40 each (`x9-real-004`, `-008`, `-009`). Only a total outage made requests
  fail (`x6-mock-001`, 5 of 5). So the gateway's normal state is close to 100%; 99% tolerates a stray failure (1 in 50 burns
  at 2×, below every alert) and pages quickly on an outage.
- **Latency 5 s, 95%.** Normal answers are well under 5 s: real T2 answers p50 1,874 ms (cache MISS, n = 10) and 950 ms
  (HIT, n = 30) in `x9-real-004`; the warm local model p50 2,705 ms and p95 3,099 ms one at a time (`l2-mock-002`, n = 30);
  the gateway adds p95 111 ms (`l1-mock-002`). The failures it must catch are far above: a hanging T1 costs 20,068 to
  20,808 ms (`x2-mock-002`), a refused connection 8,929 ms (`x5a-mock-001`), an address that never answers 41,441 ms
  (`x5b-mock-001`), a cold local model 18.4 to 21.7 s (spike S9). Two local requests at once reach p95 6,268 ms
  (`l2-mock-002`) and count as slow, which is true of this machine. 95% leaves room for an occasional cold start.
  Weakness: no real p95 for T2 has been published (n = 10 and 11 MISS per run), so the real tail is not known.
- **Degraded 90%.** In the judged real runs the cloud served every request except in the deliberate wrong-key runs. The
  quota guard sends every request after the day's 40th counted call to T3 by design, so a busy day burns this budget. That
  is intended: it is how the dashboard says the free quota is gone.

### 8.1 Burn-rate alerts

Burn rate = (bad share in a window) / budget. Each alert needs both its long and its short window above the threshold
(multiwindow, multi-burn-rate: the pairs recommended in the Google SRE Workbook, chapter "Alerting on SLOs", not re-read for
this spec). The short window makes the alert stop soon after the problem stops.

| Alert level | Burn rate | Realistic windows | Demo windows | Bad share that fires: availability / latency / degraded |
|---|---|---|---|---|
| Fast burn (critical) | 14.4 | 1 h and 5 min | 1 min and 15 s | 14.4% / 72% / not used |
| Slow burn (warning) | 6 | 6 h and 30 min | 5 min and 1 min | 6% / 30% / 60% |

- **Minimum traffic:** an SLO alert also needs at least 10 eligible requests in the long window (demo: 5), so one failure
  among three requests does not page **(builder's call)**. The cost: at a few requests an hour, the realistic fast burn can
  stay silent. That is stated in the runbook.
- **Degraded has a slow burn only (builder's call).** Its fast signal for the same cause is `CloudTiersDown` and
  `ServingOnlyFromT3` (§9); a fast degraded page would be a duplicate.
- **Two time scales, one loaded at a time (owner: demo scale; builder's call: how).** `rules-real.yml` and `rules-demo.yml`
  define the same alerts with different windows. `-Timescale real` (the default) loads the first, with 15 s scrape and
  evaluation; `-Timescale demo` loads the second, with 5 s. Every alert carries the label `timescale`, and every demo
  summary starts with `[DEMO]`, so a demo message can never be mistaken for a real one.

## 9. Alerts

Every alert has a `severity`, a one-line `summary`, and a `runbook_url` pointing at
`https://github.com/dangodaniel80-web/llm-gateway/blob/main/docs/runbook.md#<alert name in lower case>` (one heading per
alert in a new runbook section). The links work once the runbook is pushed.

| Alert | Fires when | Severity | Wait before firing, real / demo |
|---|---|---|---|
| `AvailabilityFastBurn` **(owner)** | availability fast burn (§8.1) | critical | none |
| `AvailabilitySlowBurn` **(owner)** | availability slow burn | warning | none |
| `LatencyFastBurn` **(owner)** | latency fast burn | critical | none |
| `LatencySlowBurn` **(owner)** | latency slow burn | warning | none |
| `DegradedSlowBurn` **(owner: SLO; builder's call: slow only)** | degraded slow burn | warning | none |
| `CloudTiersDown` **(owner)** | the newest row says the `path` or `account` breaker is open or half-open, and that row is younger than 5 min (demo 1 min); label `breaker` | warning | none |
| `ServingOnlyFromT3` **(owner)** | in the last 5 min (demo 1 min) at least 3 eligible requests were served, all by T3 | warning | none |
| `QuotaNearCap` **(owner)** | `gateway_quota_used_today` ≥ 80% of `gateway_quota_daily_cap` (32 of 40) | warning | none |
| `GatewayDown` **(owner)** | `gateway_up` = 0 after `gateway_seen_up` = 1 (it was up, now it is not) | critical | 1 min / 15 s |
| `ExporterDown` **(owner)** | Prometheus cannot scrape the exporter | critical | 1 min / 15 s |
| `GatewayLogUnreadable` **(builder's call)** | the database exists but reads keep failing. A missing file is not an alert (§7.1): it is shown by `-Action status` and the dashboard | warning | 2 min / 30 s |
| `GatewayAbsorbedErrors` **(builder's call)** | `log_errors` or `policy_errors` rose in 15 min (demo 1 min) | warning | none |

Severities: **critical** means requests fail or are slow, or the monitoring cannot see; **warning** means requests are still
answered but worse than they should be **(builder's call)**. Both go to Telegram and the desktop.

**Monitoring runs alongside a gateway session (builder's call).** Start the monitoring, then the gateway; nothing alerts
while the gateway is still starting. Stopping the gateway on purpose while the monitoring runs sends `GatewayDown`, which
is true. The runbook says to stop the monitoring first, or to add a silence in Alertmanager for a planned stop. The demo
driver adds a 10-minute silence for `GatewayDown` before it stops its gateway, and its measurements end there.

## 10. Notifications

### 10.1 Alertmanager

- One receiver with both a Telegram and a webhook target, so each notification goes to both.
- **Grouping (owner: group duplicates):** `group_by: [alertname, timescale]`. Realistic: wait 30 s before the first
  message, 5 min between updates, repeat a still-firing alert every 4 h. Demo route (matches `timescale="demo"`): 5 s,
  30 s, 1 h **(builder's call: the timings)**.
- `send_resolved: true` on both targets **(owner)**.
- **Inhibition (builder's call):** while `GatewayDown` or `ExporterDown` fires, warning alerts are held back, because they
  would be stale or caused by the same thing.
- `amtool check-config` must pass for every Alertmanager file (§15).

### 10.2 Telegram (owner)

- Alertmanager's own Telegram receiver. Version 0.35.1 reads the token from `bot_token_file` and the chat from
  `chat_id_file` **[V]** (`docs/configuration.md` at tag v0.35.1). The committed `alertmanager.yml` only names two files
  in the git-ignored `monitoring/runtime/`.
- `-Action start` writes those two files from `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env` (never printed),
  limits them to the current user with `icacls` **(builder's call)**, and `-Action stop` deletes them.
- If either value is missing, start stops with a message, unless `-NoTelegram` is given, which loads
  `alertmanager-desktop.yml` (pop-ups only) **(builder's call)**.
- The one-time setup that put both values in `.env`, `scripts/telegram_setup.ps1` and `scripts/telegram_setup.bat`, is kept
  unchanged and described in the runbook **(owner)**. The `.bat` runs the script with `-ExecutionPolicy Bypass` for that one
  process; the machine's policy is not changed.
- Message, from a committed template: first line `FIRING` or `RESOLVED`, the alert name, the severity and `[DEMO]` if it
  applies; then the summary; then the runbook link. Plain text, kept short for a phone screen.

### 10.3 Desktop pop-up (owner)

- `monitoring/desktop_notifier.py`: a standard-library HTTP server on `127.0.0.1:9109` that takes Alertmanager's webhook
  JSON and shows one pop-up per notification (title `FIRING: <alert>` or `RESOLVED: <alert>`, body the summary).
- The pop-up uses Windows' own toast API from a hidden `powershell.exe -NoProfile -Command` child: no module, no `.ps1`
  file, so no execution-policy change **[INF]**. The alert text reaches the child through environment variables, never
  inside the command string, so text from an alert cannot run as a command **(builder's call)**.
- Whether the toast shows under Windows PowerShell's app id is **[TEST]**. Fallback if not: a tray balloon through
  `System.Windows.Forms.NotifyIcon`, also built in.
- Every notification is logged as one JSON line in `monitoring/runtime/notifier.log`: received time, alert, status, and
  the time the pop-up call returned. The demo measures from this log (§16).

## 11. Dashboard (owner: panels; optional)

Provisioned at start from files in the repo: a Prometheus data source and `monitoring/grafana/dashboards/gateway.json`.

| Panel | Shows |
|---|---|
| SLO status | Each SLO's current share (over the slow long window and over 30 days) against its target |
| Error budget left | 30-day budget remaining per SLO: 1 − bad ÷ (budget × eligible) |
| Tier mix | Requests per second by tier served, stacked, plus routed around |
| Latency | p50 and p95 from the duration histogram, with a line at 5 s |
| Failovers | Failovers per minute and failover time p95 |
| Breaker state | `path` and `account` over time |
| Quota today | Upstream calls today against the cap; hypothetical spend today |
| Health | Gateway up, exporter up, age of the newest row, absorbed errors |

Grafana settings **(builder's call)**: listens on 127.0.0.1 only; anonymous viewing, no login form (the dashboard is
edited in the JSON file, not in the browser); usage reporting and update checks off; its data in `monitoring/runtime/`.
In the demo the 30-day panels hold only demo data.

## 12. The launcher: `scripts/run_monitoring.ps1`

| Action | What it does |
|---|---|
| `-Action install [-Grafana]` | Downloads the pinned archives of `monitoring/versions.json` into `tools\` (git-ignored), checks each SHA-256 with `Get-FileHash` before unpacking (a mismatch deletes the file and stops), unpacks (`Expand-Archive`; Windows' own `tar.exe` for Grafana's `.tar.gz`), deletes the archive. Refuses if less than 2 GB of disk would remain **(builder's call)**. Grafana only with `-Grafana` |
| `-Action start (-RunId <id> \| -Real) [-Timescale real\|demo] [-DailyCap <n>] [-GatewayPort 4000] [-Grafana] [-NoTelegram]` | Checks the binaries and ports, writes the Telegram files, starts the exporter, the notifier, Alertmanager, Prometheus and (if asked) Grafana in hidden windows with logs in `monitoring\runtime\logs\`, records their process ids, waits until each is ready, prints the URLs. Refuses if the stack already runs |
| `-Action stop` | Stops only the processes it recorded (whole process tree), deletes the Telegram files |
| `-Action status` | Per part: running, ready, RAM (working set); alerts firing now; age of the newest row |

- `-DailyCap` defaults to `UPSTREAM_DAILY_CAP` from the shell, else (with `-Real`) `.env`, else `.env.example` (40): the
  launcher's own order. Harness runs set the cap to 100,000 (`GUARDS_OFF`), so the demo passes `-DailyCap 100000`; otherwise
  `QuotaNearCap` would fire after 32 mock calls **(builder's call)**.
- Like `run_gateway.ps1`, it never sets `GATEWAY_MODE` or `GATEWAY_DB` and never writes to `data\`.
- Prometheus keeps one data folder per database (`monitoring\runtime\prometheus\<database name>`), so mock and real
  series never mix **(builder's call)**.
- If PowerShell's execution policy refuses the script, the user is told; the policy is not changed (`Agents.md`).

### 12.1 Pinned downloads (owner: pinned and checked; builder's call: which versions)

| Tool | Version | File | Size | SHA-256 | Source |
|---|---|---|---|---|---|
| Prometheus | 3.13.7 | `prometheus-3.13.7.windows-amd64.zip` | 102.2 MB | `425a8f6abe9c251f3534803b45db1af59bda57449e2c294df3250b78085546a8` | GitHub release v3.13.7, `sha256sums.txt` |
| Alertmanager | 0.35.1 | `alertmanager-0.35.1.windows-amd64.zip` | 41.5 MB | `89deab50f465f3d7eb79f392d87493ac1972c6ffdefe617c0699458af933cfcf` | GitHub release v0.35.1, `sha256sums.txt` |
| Grafana OSS (optional) | 13.3.3 | `grafana_13.3.3_47869993230_windows_amd64.tar.gz` | 473.8 MB | `df27f4232c0ba581c7a28552a23d0e1dfb256b8cb98c1a7366d6ec5d442625af` | grafana.com download API for 13.3.3, its `sha256` field |

All read on 2026-12-14 **[V]**. Prometheus 3.13 is the current long-term-support line, supported to 2027-07-31 **[V]**
(prometheus.io release cycle); 3.17.0 was three days old. Grafana 13.3.3 is a patch release of 13.3; 13.4.0 was six days
old. Unpacked sizes are not known yet; Grafana is the largest part on a disk with 5.8 GB free.

## 13. Secrets and the secret scan (owner)

- `.env.example` gains two placeholders under an "Alerting" heading: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, both empty.
- `scripts/check_secrets.py` gains:
  - a rule `telegram-bot-token` for the token's shape (digits, a colon, 30 or more of `A-Za-z0-9_-`; the same shape
    `telegram_setup.ps1` checks);
  - `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in the names whose non-empty assignment is a finding;
  - a rule `telegram-chat-id` for a numeric `chat_id:` in a config file;
  - `tools/` and `monitoring/runtime/` as folders that can never be committed, even if `.gitignore` is edited.
  Each rule gets a test in `tests/test_check_secrets.py` that fails before the change.
- `telegram_setup.ps1` and `telegram_setup.bat` are scanned like every file git would add; both pass today **[V]**.
- The token never appears on a command line (Alertmanager reads its file), in Prometheus, in the dashboard or in the
  notifier log. Alertmanager might print the Bot API address, which contains the token, in an error log **[INF]**. That log
  sits in `monitoring/runtime/` (ignored and blocked by the scanner), and a test with a made-up token checks what it prints.

## 14. Files

**New**

```
monitoring/
├── exporter.py  desktop_notifier.py  versions.json
├── prometheus/  prometheus-real.yml  prometheus-demo.yml  rules-real.yml  rules-demo.yml
│   └── tests/   rules-real.test.yml  rules-demo.test.yml
├── alertmanager/  alertmanager.yml  alertmanager-desktop.yml  telegram.tmpl
├── grafana/  grafana.ini  provisioning/  dashboards/gateway.json
└── runtime/  (git-ignored: Telegram files, Prometheus data, Grafana data, logs, process ids)
tools/        (git-ignored: the unpacked binaries)
scripts/run_monitoring.ps1
harness/demo_alerts.py
tests/test_exporter.py  test_desktop_notifier.py  test_monitoring_config.py
docs/monitoring-spec.md  incident-002.md  amendment-m10.md
```

**Changed:** `requirements.txt`, `.env.example`, `.gitignore`, `scripts/check_secrets.py`, `tests/test_check_secrets.py`,
`harness/faults.py` (an optional fixed port for `Gateway`; the default stays a free port), `scripts/report.py` and
`tests/test_report.py` (availability without caller errors, §8), `README.md`,
`docs/runbook.md`, `docs/architecture.md`, `docs/results.md`, `docs/case-study.md`, `docs/PRD.md` and `docs/TRD.md`
(through amendment M10, §17).

**Unchanged:** everything in `gateway/`.

## 15. Tests (owner: the list; builder's call: the cases)

| Check | Proves |
|---|---|
| `tests/test_exporter.py`, on a temporary database built from `gateway/schema.sql` | Eligibility (rejects and caller errors excluded); each SLO's good and bad, including exactly 5,000 ms; failovers; breaker gauge from the newest row; quota for today only (UTC); absorbed errors; rows added between two scrapes counted once; a restart gives the same totals; a missing file is not an error; nulls become `none`; the file is opened read-only and left unchanged; the liveness probe up and down against a local stub |
| `tests/test_desktop_notifier.py` | Firing and resolved payloads, grouped alerts, the log line, alert text passed by environment variable and never in the command (the pop-up call is injected, so tests show no pop-up) |
| `promtool check config` | Both Prometheus files |
| `promtool check rules` | Both rule files |
| `promtool test rules` | For **every alert in both time scales**: one case where it fires and one where it stays quiet (just under the threshold, and too little traffic) |
| `amtool check-config` | Both Alertmanager files, with made-up token and chat files in a temporary folder |
| `tests/test_monitoring_config.py` | The two rule files define the same alerts with the same severities; every alert has a summary and a runbook link whose heading exists in `docs/runbook.md`; it runs `promtool` and `amtool` when `tools\` holds them and is skipped, saying so, when it does not |
| `scripts/check_secrets.py` and the pre-commit hook | Pass, with no token in any committed file |
| The full test command and the syntax check of `Agents.md` §3 | Pass (`monitoring` is added to the syntax check's folders) |

Building is test-first wherever there is behaviour to test.

## 16. The end-to-end demo: scenario A1 (mock only)

```powershell
.\scripts\run_monitoring.ps1 -Action start -RunId a1-mock-001 -Timescale demo -DailyCap 100000
```

```powershell
.\.venv\Scripts\python.exe harness\demo_alerts.py --run-id a1-mock-001
```

`harness/demo_alerts.py` **(builder's call: a new driver)** reuses the harness's mock upstream, launcher and client. The
existing runners cannot hold steady traffic for minutes while faults change on a clock. It checks that the monitoring is up
in the demo time scale, starts a mock T1/T2 upstream and a mock T3 (no 1 GB model in RAM), starts the gateway with the
launcher on 127.0.0.1:4000 with guards off, then sends one request every 2 s (up to 16 in flight) through these phases:

| Phase | Starts at | Fault on the mock | Expected |
|---|---|---|---|
| Healthy | 0:00 | none | no alert |
| T1 hangs **(owner)** | 2:00 | T1 `hang`, held 30 s (mock `--hang-s 30`; the gateway gives up after 20 s and T2 answers) | `LatencyFastBurn`, then `LatencySlowBurn`. No breaker opens: a T1 timeout is a model error (`x2-mock-002` **[V]**) |
| T1 and T2 down | 6:00 | T1 `503`, T2 `503` | `CloudTiersDown`, `ServingOnlyFromT3`, `DegradedSlowBurn`; the latency alerts resolve (mock T3 is fast). The same outage as incident-001 |
| Recovered | 10:00 | both `ok` | Everything resolves after the breaker's 60 s probe and the short windows |
| End | when all have resolved, at most 16:00 | n/a | n/a |

**Measured** (UTC, from the driver's clock, polling every second):

| Interval | Source |
|---|---|
| Fault set → alert firing | Prometheus `/api/v1/alerts` |
| Fault set → Telegram sent | Alertmanager's `alertmanager_notifications_total{integration="telegram"}` rising (and `..._failed_total` not rising) |
| Fault set → pop-up reported shown | `notifier.log`: the pop-up call returned success (not proof it was seen) |
| Fault set → Telegram on the phone | **Not measurable from the laptop.** Read from the screen recording and entered by hand, marked "manual" |
| Recovery → resolved | The same three sources for the resolved messages |
| RAM of the monitoring | Working set of each monitoring process every 5 s: peak and mean per process; lowest available RAM (the harness's RAM watch, floor 512 MB) |

**Checks** (written to `verdict.json`; a failure is published, never tuned away): no alert in the healthy phase; each
expected alert fires in its phase and resolves after recovery; no Telegram or webhook send failed; each firing and resolved
message reached both targets; the mock upstream's request counts equal the T1/T2 attempts in the log (the monitoring made
no upstream call); `data\real.db`'s count for today is the same before and after (read-only).

**Results:** `results/a1-mock-001/` holds `run.json`, `verdict.json` (with the timeline) and `summary.json` (from
`report.py`); raw logs stay git-ignored. Run ids `a1-mock-NNN` **(builder's call: the name)**.

**Two runs, so recording cannot spoil the measurement (builder's call).** RAM is the main risk: seven earlier runs stopped
below the floor, and a screen recorder or Grafana adds to the load.
- `a1-mock-001`: measured, without Grafana and without a screen recorder. It gives every laptop-side time and the RAM.
- `a1-mock-002`: the recorded run, with the owner and the phone present, and Grafana if RAM allows. It gives the phone
  arrival times (marked "manual") and the video. Its laptop-side times are published too, labelled as taken while recording.
- Each is published under its own run id; a run stopped by the RAM floor is published as not completed.

## 17. Documents, and amendment M10

To write or update once the demo has run, with measured numbers only, each with its run id, failures included **(owner)**:

- `docs/incident-002.md`: the incident-001 outage, now detected: timeline with detection and notification times, impact,
  lessons.
- `README.md`: a results row, a documents row (this spec, incident-002, amendment-m10), the status line.
- `docs/runbook.md`: install and Telegram setup (the two setup scripts), start, stop and status, the demo, a section per
  alert (what it means, what to do), and troubleshooting rows (no pop-up: Focus Assist; Telegram send failed).
- `docs/architecture.md`: the diagram of §6, the components, the ports, the repository layout, decisions.
- `docs/results.md`: a monitoring table in its existing style.
- `docs/case-study.md`: the "no alerting" limit replaced by what exists and what it still cannot see.

**Amendment M10** (`docs/amendment-m10.md`), approved together with this spec: `Agents.md` §6 asks for an amendment before
the approved PRD, TRD or architecture changes. It changes:

| Approved text | Change | Why |
|---|---|---|
| PRD non-goals: "No dashboard or UI of our own" | No UI for the gateway itself; an optional local monitoring dashboard (Milestone 10) | The owner asked for a Grafana dashboard |
| TRD §8, availability: `successes / (requests − intentional_rejects)` | Also leaves out caller errors (400, 413, 422); `report.py` follows (approved, §8) | The owner's SLO definition; one definition everywhere |
| TRD NFR-7 and architecture D10: third-party Python packages limited to `litellm[proxy]` and `pytest` | Adds `prometheus-client` for the exporter only; gateway, harness, mock upstream and report stay as they are | The owner named it for the exporter |
| Architecture §1, §2, §9, §11, §12 | The monitoring components, ports, diagram, layout and decisions | New components |

The local, untracked `Agents.md` gets the new folder, commands and dependency.

## 18. New dependencies and downloads (owner: as few as possible)

| What | Why | Alternative not taken |
|---|---|---|
| `prometheus-client==0.26.0` (Python, released 2026-07-24, needs Python ≥ 3.9 **[V]**), pinned in `requirements.txt` | Named by the owner for the exporter; writes the text format and histograms correctly | Writing the format by hand with the standard library |
| Prometheus, Alertmanager, Grafana binaries (§12.1) | Named by the owner; downloaded to `tools\`, not installed system-wide, not committed | n/a |

Nothing else: the notifier is standard library plus Windows' own toast API, the launcher is PowerShell, the demo driver
reuses the harness. Installing any of these, and editing `requirements.txt`, happens only after this spec is approved.

## 19. Risks and limits

- **Nothing watches the watchers.** If Prometheus or Alertmanager stops, no alert is sent; `-Action status` shows it.
- **Breaker state comes from the newest row.** With no traffic it is the last state seen; `CloudTiersDown` ignores rows
  older than 5 min (demo 1 min).
- **Low traffic silences the SLO alerts** below the minimum of §8.1.
- **Phone delivery depends on the internet and Telegram**, and its time can only be read from the recording.
- **Pop-ups can be hidden** by Focus Assist, or the app id may not work (§10.3, fallback).
- **The latency threshold** rests on real p50s and mock or local p95s; the real T2 tail is unknown.
- **Mock numbers show the monitoring's timing**, not how a real provider fails.
- **RAM and disk are tight:** 1.6 GB available and 5.8 GB free disk when this was written. Grafana is optional for that
  reason and the demo uses a mock T3.

## 20. Decisions left to the builder and made here

1. Ports 9108 (exporter), 9109 (notifier), 9090, 9093, 3000 (§6).
2. Counters rebuilt from the whole log on start; SLO classification in Python, not PromQL (§7.1).
3. Liveness from the gateway's `/health/liveliness`, and no alert on silence alone (§7.3).
4. The three SLO numbers, the 5 s threshold, the burn rates, the windows and the traffic minimum (§8).
5. Degraded service has a slow burn only (§8.1).
6. Two extra alerts, `GatewayLogUnreadable` and `GatewayAbsorbedErrors`, the severity scheme, and inhibition (§9, §10.1).
7. Grouping and repeat timings (§10.1).
8. Telegram files limited with `icacls` and deleted on stop; `-NoTelegram` (§10.2).
9. Pop-up through Windows' own toast API, with alert text passed by environment variable (§10.3).
10. Grafana: anonymous viewing, no login form, no phone-home (§11).
11. The pinned versions, the 2 GB disk floor, `-DailyCap` (§12).
12. A new demo driver, the run-id prefix `a1`, port 4000, the phase timings, a mock T3 (§16).
13. A request nothing served is left out of degraded service (§8).
14. `GatewayDown` only after the gateway was seen up; monitoring runs alongside a gateway session; the demo silences
    `GatewayDown` before its planned stop; a missing database is not an alert (§7.3, §9).
15. One Prometheus data folder per database (§12).
16. Two demo runs: one measured, one recorded (§16).
