# Runbook: operate and troubleshoot the gateway

Run every command from the repo folder in PowerShell, and call the venv interpreter by path (no activation). PowerShell 5.1
has no `&&`; run one command at a time.

## 1. Set up (once)

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
git config core.hooksPath scripts/hooks
```

The last line makes every commit run the secret scan. For the local model, install Ollama and pull it:

```powershell
ollama pull qwen2.5-coder:1.5b
```

For real mode only: copy `.env.example` to `.env` and fill it in yourself ([setup-cloudflare.md](setup-cloudflare.md)).
Never paste its values anywhere.

For the monitoring (§7), download Prometheus and Alertmanager into the git-ignored `tools\` folder. Each archive's SHA-256 is
checked against `monitoring\versions.json` before it is unpacked; add `-Grafana` for the optional dashboard (a 474 MB download):

```powershell
.\scripts\run_monitoring.ps1 -Action install
```

For alerts on your phone, create a Telegram bot with @BotFather, put its token after the = sign on the `TELEGRAM_BOT_TOKEN` line of `.env`, then
double-click `scripts\telegram_setup.bat` (or run `scripts\telegram_setup.ps1`). It checks the token with Telegram without
showing it, waits for you to message the bot, saves your chat id as `TELEGRAM_CHAT_ID` in `.env` and sends a test message.
The `.bat` runs the script with `-ExecutionPolicy Bypass` for that one run; your machine's policy is not changed.

## 2. Practise in mock mode (no quota, no `.env`)

Three servers, each in its own shell. The mock upstream stands in for OpenRouter:

```powershell
.\.venv\Scripts\python.exe mock_upstream/server.py
```

A second one stands in for the local model, so nothing heavy is loaded:

```powershell
.\.venv\Scripts\python.exe mock_upstream/server.py --port 9101
```

The gateway (a `-RunId` can be used once; pick a new one each time):

```powershell
$env:T3_MODEL = 'openai/mock-t3'; $env:T3_API_BASE = 'http://127.0.0.1:9101/t1/v1'; .\scripts\run_gateway.ps1 -Mode mock -RunId demo-001
```

Leave out the two `$env:` settings to use the real local model (Ollama must be running). They stay set in that shell: close it
before a real run.

In a fourth shell, check it is up, then send three requests:

```powershell
Invoke-RestMethod http://127.0.0.1:4000/health/liveliness
```

```powershell
.\.venv\Scripts\python.exe harness\client.py --mode mock --run-id demo-001 --n 3 --out data\demo-001.jsonl
```

Each line shows the status and the tier that answered. Now break T1 and send again; T2 answers:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:9100/__admin/fault -ContentType 'application/json' -Body '{"tier":"t1","mode":"503"}'
```

```powershell
.\.venv\Scripts\python.exe harness\client.py --mode mock --run-id demo-001 --n 2 --start 3 --out data\demo-001.jsonl
```

Break T2 as well. The first request tries both and T3 answers; the next skips the cloud (the `path` breaker):

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:9100/__admin/fault -ContentType 'application/json' -Body '{"tier":"t2","mode":"503"}'
```

```powershell
.\.venv\Scripts\python.exe harness\client.py --mode mock --run-id demo-001 --n 2 --start 5 --out data\demo-001.jsonl
```

Stop the gateway and both mock servers with Ctrl+C, then print the report:

```powershell
.\.venv\Scripts\python.exe scripts\report.py demo-001 --client-log data\demo-001.jsonl --no-write
```

## 3. Run for real

**Cost:** every T1 or T2 answer that is not a cache HIT counts one of the 40 calls a day the gateway allows (OpenRouter
allows 50). Close heavy apps first: starting the gateway takes 600 to 1,000 MB and loading the local model about 1.1 GB
([amendment-m7.md](amendment-m7.md) C9). See today's count (reads only; the day is UTC):

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; print(sqlite3.connect('file:data/real.db?mode=ro', uri=True).execute('select day_utc, upstream_calls from quota_state order by day_utc desc limit 3').fetchall())"
```

Start Ollama, then the gateway in its own shell:

```powershell
.\scripts\run_gateway.ps1 -Mode real
```

Send one request from another shell:

```powershell
.\.venv\Scripts\python.exe harness\client.py --mode real --run-id manual-001 --n 1
```

Stop with Ctrl+C. Print the report:

```powershell
.\.venv\Scripts\python.exe scripts\report.py manual-001 --no-write
```

Your own program points at `http://127.0.0.1:4000/v1`, model `gateway-default`, with `LITELLM_MASTER_KEY` as its API key.
Streaming is not supported, and `max_tokens` is capped at 256.

## 4. Where to look

| What | Where |
|---|---|
| Is it up | `/health/liveliness`. `/health` (needs the key) calls the local model only: the cloud models are excluded in `config.yaml` |
| Which tier answered, and why not the first | response headers `x-gateway-tier`, `x-gateway-failover-reason`, `x-gateway-request-id` |
| One row per request | `data\real.db` or `data\mock-<run_id>.db`; summarised by `scripts\report.py <run_id>` |
| Errors | the gateway's own shell |
| Cache hits and upstream status | the Cloudflare dashboard's gateway logs, filtered by metadata `run_id` (the Free plan keeps 7 days) |

## 5. Change a setting

Set it in the shell before starting the gateway, for example `$env:CLIENT_RPM = '10'`. The list and units are in
[settings.md](settings.md) §4. A restart clears the breakers and the rate-limit windows (they live in memory); the daily count
in `data\real.db` stays.

## 6. Troubleshooting

| Symptom | Cause | Do |
|---|---|---|
| `Missing ...litellm.exe` | no venv | section 1 |
| `...mock-<id>.db already exists` | the run id was used before | pick a new `-RunId` |
| `<KEY> is empty in .env` | `.env` is incomplete | fill it in yourself |
| PowerShell refuses to run the `.ps1` | execution policy | it is your machine's security setting: decide yourself whether to change it |
| The gateway does not start and names a variable | a bad value in the shell or `.env` | fix or unset it |
| Port 4000 is taken | another gateway is still running | stop it, or start with `-Port 4001` and send with `--port 4001` |
| 401 from the gateway | wrong key (in mock mode the key is `sk-mock-<RunId>`) | use the key the gateway was started with |
| 400 (`invalid_request` inside the error body) | wrong model name, no messages, `stream: true`, or a bad `max_tokens` | fix the request |
| 429 `rate_limited` with `Retry-After` | more than `CLIENT_RPM` (30) a minute from one client | wait, or slow down |
| 502 `gateway_unavailable` or 504 `gateway_timeout` | all three tiers failed | check that Ollama is running: `ollama list` |
| Everything comes from T3, report says `quota_cap` | the day's 40 calls are used | wait for the next UTC day |
| ... `quota_rpm` | more than 15 upstream calls in a minute | slow down |
| ... `budget` | the hypothetical daily budget is reached | wait for the next UTC day |
| ... `breaker_path` | both cloud tiers failed; a probe goes through after 60 s | check the network; wait |
| ... `breaker_account` | 401, 402, 403 or an account 429 | check the OpenRouter key and account |
| ... `guard_error` | a guard itself failed | read the gateway's shell for the traceback |
| T1 answers 429 again and again | T1's free pool is shared ([results.md](results.md)) | nothing: T2 takes over |
| Cloudflare refuses with 429 | the gateway's own limit, 15 requests in 60 s | slow down; a throttled T1 makes two entries per request |
| The first local answer takes much longer | the model is loading | nothing |
| `run_monitoring.ps1` says a port is in use | the monitoring already runs, or another program has the port | `-Action status`, then `-Action stop` |
| No pop-up appears | Focus Assist or notifications for Windows PowerShell are off | Windows Settings, Notifications; `monitoring\runtime\notifier.log` shows `"shown": false` when the pop-up call failed |
| No Telegram message | no internet, or a wrong token or chat id | `-Action status`; `monitoring\runtime\logs\alertmanager.err.log`; run `scripts\telegram_setup.bat` again |

## 7. Monitor and alert

The monitoring reads the gateway's log read-only and never calls a model, so it costs no quota. Start it **before** the
gateway, with the same run id (or `-Real`), in its own shell:

```powershell
.\scripts\run_monitoring.ps1 -Action start -RunId demo-001
```

Then start the gateway as in §2 or §3. Useful options: `-Timescale demo` (alerts within minutes, labelled `[DEMO]`),
`-Grafana` (the dashboard at http://127.0.0.1:3000), `-NoTelegram` (pop-ups only), `-DailyCap <n>` when the gateway runs with
another `UPSTREAM_DAILY_CAP`, `-GatewayPort 0` when no gateway is on port 4000 (the harness's own runs use random ports).
See what runs, its memory and the alerts firing:

```powershell
.\scripts\run_monitoring.ps1 -Action status
```

Stop the monitoring **before** a planned gateway stop; otherwise `GatewayDown` fires, which is true. It stops only what it
started and deletes the two Telegram files it wrote:

```powershell
.\scripts\run_monitoring.ps1 -Action stop
```

The recorded demo (scenario A1, mock, about 17 minutes: T1 hangs, then T1 and T2 fail, then recover):

```powershell
.\scripts\run_monitoring.ps1 -Action start -RunId a1-mock-002 -Timescale demo -DailyCap 100000
```

```powershell
.\.venv\Scripts\python.exe harness\demo_alerts.py --run-id a1-mock-002
```

## 8. Alerts

Each alert arrives on the phone (Telegram) and as a Windows pop-up, with a "resolved" message when it ends. Alerts from the
demo time scale start with `[DEMO]`. The numbers behind them are in [monitoring-spec.md](monitoring-spec.md) §8 and §9. First
look in every case: `.\scripts\run_monitoring.ps1 -Action status`.

### AvailabilityFastBurn

**Critical.** Many requests fail right now: at least 14.4% over the last hour and the last 5 minutes (demo: 1 minute and
15 s), with enough traffic to judge. Usually every tier is down, the local one included. Check that Ollama runs
(`ollama list`) and read the gateway's shell; the troubleshooting table (§6) lists each error.

### AvailabilitySlowBurn

**Warning.** Requests keep failing at a lower rate: at least 6% over 6 hours and 30 minutes (demo: 5 minutes and 1 minute).
Read `scripts\report.py <run_id>` for the error classes, then the troubleshooting table (§6).

### LatencyFastBurn

**Critical.** Most answers take longer than 5 s: at least 72% over the last hour and 5 minutes (demo: 1 minute and 15 s).
The usual cause is a cloud model that hangs until its 20 s timeout, then the next tier answers. The response header
`x-gateway-failover-reason` says `error_timeout`. Nothing to fix in the gateway; if it lasts, the provider is struggling.

### LatencySlowBurn

**Warning.** At least 30% of answers take longer than 5 s over 6 hours and 30 minutes (demo: 5 minutes and 1 minute). Also
caused by a cold local model (18 to 22 s for its first answer) or two local requests at once.

### DegradedSlowBurn

**Warning.** At least 60% of requests over 6 hours and 30 minutes (demo: 5 minutes and 1 minute) were answered by the local
model or routed around the cloud. Look at `route_reason` in the report: `quota_cap` means the day's free quota is used up
(it resets at 00:00 UTC); `breaker_path` or `breaker_account` means the cloud failed (see `CloudTiersDown`).

### CloudTiersDown

**Warning.** The `path` or `account` breaker is open, so requests skip both cloud models and the local model answers. `path`:
both cloud models failed in one request (network, Cloudflare or the provider); a probe goes through after 60 s and closes it
when the cloud answers. `account`: a 401, 402, 403 or account 429; check the OpenRouter key and account (§6).

### ServingOnlyFromT3

**Warning.** In the last 5 minutes (demo: 1 minute) at least three requests were answered, all by the local model. Answers
come from a much smaller model. Causes: an open breaker (see `CloudTiersDown`) or the quota cap (see `QuotaNearCap`).

### QuotaNearCap

**Warning.** Today's counted upstream calls have reached 80% of the cap (32 of 40). At the cap every request goes to the
local model until 00:00 UTC. Slow down or accept local answers; do not raise the cap above OpenRouter's 50.

### GatewayDown

**Critical.** The gateway answered its health check earlier and no longer does. If you stopped it on purpose, stop the
monitoring first next time (§7). Otherwise read the gateway's shell, then start it again with `run_gateway.ps1`.

### ExporterDown

**Critical.** Prometheus cannot read the exporter, so nothing about the gateway is being watched. Read
`monitoring\runtime\logs\exporter.err.log`, then stop and start the monitoring.

### GatewayLogUnreadable

**Warning.** The gateway's database exists but the exporter has not been able to read it for more than a minute (demo: 15 s).
Read `monitoring\runtime\logs\exporter.err.log`. The gateway itself keeps working; only the monitoring is blind.

### GatewayAbsorbedErrors

**Warning.** The gateway counted errors it absorbed: a log row it could not write (`log_errors`) or a check that failed and
was sent to the local model (`policy_errors`). Requests were still answered. Read the gateway's shell for the traceback;
`scripts\report.py <run_id>` shows the counts.

### FailoverRateHigh

**Info (silent, no notification).** More than half of recent requests failed over from T1 to T2. T1 may be degraded but T2
is covering. Visible on the Grafana dashboard only. Check the gateway log for T1 error patterns; if T1 is a free-tier model,
rate limits or provider outages are the likely cause. No action needed unless T2 also degrades.

## 9. Do not

- Delete or edit `data\real.db`: it holds the daily count.
- Bind the gateway to anything but `127.0.0.1`.
- Commit `.env`. If a key reaches a file or a log, revoke it at the provider first.
- Enable paid features, credits or retries ([PRD.md](PRD.md), amendment P5).
