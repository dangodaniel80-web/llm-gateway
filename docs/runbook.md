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

## 7. Do not

- Delete or edit `data\real.db`: it holds the daily count.
- Bind the gateway to anything but `127.0.0.1`.
- Commit `.env`. If a key reaches a file or a log, revoke it at the provider first.
- Enable paid features, credits or retries ([PRD.md](PRD.md), amendment P5).
