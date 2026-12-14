# Monitoring and alerting: implementation plan (Milestone 10)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to
> implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the monitoring and alerting of [monitoring-spec.md](monitoring-spec.md): an exporter over the gateway's
SQLite log, Prometheus rules for three SLOs and the alerts of spec §9, Alertmanager to Telegram and a desktop pop-up, an
optional Grafana dashboard, one launcher, and a measured mock demo (A1).

**Architecture:** A Python exporter reads the run's database read-only and serves metrics on 127.0.0.1:9108. Prometheus
(3.13.7) scrapes it and evaluates recording and alert rules, one rule file per time scale. Alertmanager (0.35.1) sends to
Telegram (token and chat id from git-ignored files) and to a standard-library webhook receiver that shows a Windows toast.
`scripts/run_monitoring.ps1` installs, starts, stops and checks it all.

**Tech stack:** Python 3.14 (`prometheus-client==0.26.0`, otherwise standard library), PowerShell 5.1, Prometheus
3.13.7, Alertmanager 0.35.1, Grafana OSS 13.3.3 (optional), pytest, `promtool`, `amtool`.

**Spec:** [docs/monitoring-spec.md](monitoring-spec.md), approved 2026-12-14. Read it first; this plan argues from it.

## Global constraints

- `gateway/` is not touched: `gateway_core.py`, `gateway_hooks.py`, `config.yaml`, `schema.sql` (spec §3).
- Every database read is `sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)`; nothing writes to
  `data\` (spec §3, §7.1).
- No call to OpenRouter, Cloudflare or any model. The only gateway call is `GET /health/liveliness` (spec §7.3).
- Every listener binds `127.0.0.1`. Ports: exporter 9108, notifier 9109, Prometheus 9090, Alertmanager 9093, Grafana 3000
  (spec §6). Alertmanager runs with `--cluster.listen-address=` (empty).
- Pinned downloads and SHA-256 values exactly as spec §12.1; binaries only under `tools\`; never committed.
- Secrets: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` only in `.env` and in `monitoring\runtime\` files; never printed,
  never on a command line, never in a committed file (spec §13).
- PowerShell 5.1: no `&&`, no ternary, no `??`. Do not change the execution policy (`Agents.md` §3).
- Python: type hints on public functions, small functions, no dead code, comments only for the why (`Agents.md` §5).
  Times UTC ISO 8601; durations integer ms in rows, seconds in metrics (Prometheus convention).
- Docs: plain words; no "portfolio", "recruiter", "interview" or "resume"; no tool or assistant attribution anywhere.
- **No commits.** The owner approves every commit. At the end, ask once, with the list of changed files.
- Every published number names its run id and mode, and failures are published (`Agents.md` §8, §9).
- Done means: `.\.venv\Scripts\python.exe -m pytest tests -q` passes; `compileall` passes over
  `gateway harness scripts mock_upstream tests monitoring`; `scripts/check_secrets.py` passes.

## Review focus

The spec does not name these inputs, but each is likely to meet a real user. Each has a test in the task named.

1. **A database from before schema version 2** (no `counters` table): the exporter reports 0 absorbed errors and keeps
   running. Test in Task 4.
2. **Rows full of nulls** (a rejected request: no tier, no `total_ms`, no `breaker_state`, no `failover_ms`): counted, never
   a crash, left out of the histograms and the breaker gauge. Test in Task 4.
3. **A new UTC day**: `quota_state` holds only yesterday, so today's quota reads 0, not yesterday's 39. Test in Task 4.
4. **Stale process ids** after a reboot or a crash: `stop` must never kill an unrelated process that reused a recorded id.
   Check in Task 9.
5. **Alert text with quotes, `&`, `<`, `>`, `$`, backticks and non-ASCII** (`≤`, `—`): the pop-up shows it as text and
   nothing runs; Telegram is sent as plain text. Tests in Task 5 and Task 7.

---

### Task 1: Secret scan and ignore rules for the new files

**Files:**
- Modify: `scripts/check_secrets.py`, `.env.example`, `.gitignore`
- Test: `tests/test_check_secrets.py`

- [ ] **Step 1: Write the failing tests** in `tests/test_check_secrets.py` (fake values assembled at run time, as the file
  already does):

```python
FAKE_TG = "1234567" + "890:" + "AAH" + "x7Q" * 11          # digits, colon, 35 token characters

def test_telegram_bot_token_flagged():
    assert "telegram-bot-token" in rules(f"token {FAKE_TG}")
    assert rules("1234567890:AAH...") == set()              # the example in telegram_setup.ps1

# names assembled at run time too: TG_TOKEN = "TELEGRAM_" + "BOT_TOKEN", TG_CHAT = "TELEGRAM_" + "CHAT_ID"
def test_telegram_names_are_secret_assignments():
    assert "env-assignment" in rules(f"{TG_TOKEN}=abc")
    assert "env-assignment" in rules(f"{TG_CHAT}=" + "123456789")
    assert rules(f"{TG_TOKEN}=") == set()

def test_numeric_chat_id_in_a_config_is_flagged():
    assert "telegram-chat-id" in rules("        chat_" + "id: 123456789")
    assert rules("chat_id_file: ../runtime/telegram_chat_id") == set()

def test_monitoring_runtime_and_tools_can_never_be_committed():
    assert cs.forbidden("tools/prometheus/prometheus.exe") == "forbidden-folder"
    assert cs.forbidden("monitoring/runtime/telegram_bot_token") == "forbidden-folder"
    assert cs.forbidden("monitoring/exporter.py") is None
```

- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_check_secrets.py -q`. Expected: the four new tests
  FAIL.
- [ ] **Step 3: Implement.** In `check_secrets.py`: add `TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID` to `SECRET_ENV_NAMES`; add
  `("telegram-bot-token", re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}"))` and
  `("telegram-chat-id", re.compile(r"\bchat_id\s*:\s*-?\d{5,}"))` to `LINE_RULES`; in `forbidden()`, also return
  `"forbidden-folder"` when `p.parts[0] == "tools"` or `p.parts[:2] == ("monitoring", "runtime")`. In `.env.example`, add
  after the plugin parameters:

```
# Alerting (Milestone 10). Filled by scripts/telegram_setup.ps1; never commit the values.
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

  In `.gitignore`, add `tools/` and `monitoring/runtime/` under a `# Monitoring binaries and runtime state` heading.
- [ ] **Step 4: Run** the same tests (PASS), then `.\.venv\Scripts\python.exe scripts/check_secrets.py` (PASS: the two
  Telegram setup scripts are among the files scanned).

### Task 2: Availability leaves out caller errors (amendment M10, TRD §8)

**Files:**
- Modify: `scripts/report.py` (`summarize`)
- Test: `tests/test_report.py`

- [ ] **Step 1: Write the failing test** `test_availability_leaves_out_caller_errors`: build rows with `_row`-style
  helpers already in the file: 4 successes, 1 rate-limit reject (`intentional_reject=1`), 1 caller error
  (`http_status=400, success=0, error_class="caller"`), 1 failure (`success=0, error_class="model"`). Assert
  `s["slo"]["availability"] == {"value": pytest.approx(4 / 5), "n": 5}` and that `error_rate_after_fallback` is
  `{"value": pytest.approx(1 / 5), "n": 5}`.
- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_report.py -q`. Expected: the new test FAILS (n is 6
  today); the existing ones pass.
- [ ] **Step 3: Implement.** In `summarize`, compute `caller = sum(r["error_class"] == "caller" for r in rows)` and
  `effective = n - rejects - caller`; add `"caller_errors": caller` beside `"intentional_rejects"` in the `slo` block and
  `(caller errors: N)` to the `render` line that prints rejects.
- [ ] **Step 4: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_report.py tests/test_scenarios.py -q`. Expected:
  PASS. Then confirm no committed result changes: for every `results/*/summary.json`, `"caller"` does not occur (already
  checked 2026-12-14; re-run the search).

### Task 3: The SLO classifier

**Files:**
- Create: `monitoring/exporter.py` (classifier only in this task; no `__init__.py`: the scripts run by path and the tests
  put `monitoring` on `sys.path`)
- Modify: `tests/conftest.py` (add `"monitoring"` to the `sys.path` loop), `requirements.txt` (add
  `prometheus-client==0.26.0`)
- Test: `tests/test_exporter.py`

**Interfaces:**
- Produces: `LATENCY_THRESHOLD_MS = 5000`; `classify(row: Mapping[str, object]) -> dict[str, Optional[str]]` returning
  `{"availability": ..., "latency": ..., "degraded": ...}`, each `"good"`, `"bad"` or `None` (not counted).

- [ ] **Step 1: Install the dependency.** `.\.venv\Scripts\python.exe -m pip install prometheus-client==0.26.0`, then
  `.\.venv\Scripts\python.exe -c "import prometheus_client; print(prometheus_client.__file__)"` shows a path inside `.venv`.
- [ ] **Step 2: Write the failing tests** (a helper `row(**kw)` fills every column with the schema's defaults: success 1,
  `intentional_reject` 0, `tier_served` "T1", `routed_around` 0, `total_ms` 100, `error_class` None):

```python
def test_rejects_and_caller_errors_count_for_no_slo():
    none = {"availability": None, "latency": None, "degraded": None}
    assert ex.classify(row(success=0, intentional_reject=1, error_class="rate_limited", tier_served=None)) == none
    assert ex.classify(row(success=0, http_status=400, error_class="caller", tier_served=None)) == none

def test_latency_boundary_is_inclusive_at_5000_ms():
    assert ex.classify(row(total_ms=5000))["latency"] == "good"
    assert ex.classify(row(total_ms=5001))["latency"] == "bad"

def test_failed_request_is_bad_for_availability_and_absent_from_latency_and_degraded():
    c = ex.classify(row(success=0, http_status=502, error_class="model", tier_served=None, total_ms=5513))
    assert c == {"availability": "bad", "latency": None, "degraded": None}

def test_degraded_is_t3_or_routed_around():
    assert ex.classify(row(tier_served="T2"))["degraded"] == "good"
    assert ex.classify(row(tier_served="T3"))["degraded"] == "bad"
    assert ex.classify(row(tier_served="T3", routed_around=1, route_reason="breaker_path"))["degraded"] == "bad"
    assert ex.classify(row(success=0, tier_served=None, routed_around=1, route_reason="guard_error"))["degraded"] == "bad"

def test_empty_content_is_a_failure():  # HTTP 200 with no content is success 0 in the log (TRD 8)
    assert ex.classify(row(http_status=200, success=0, error_class="model"))["availability"] == "bad"
```

- [ ] **Step 3: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_exporter.py -q`. Expected: FAIL (no module).
- [ ] **Step 4: Implement `classify`** in `monitoring/exporter.py` per spec §8 (eligible = not `intentional_reject` and
  `error_class != "caller"`; latency only for successful eligible rows; degraded bad if `tier_served == "T3"` or
  `routed_around`, good if `tier_served in ("T1", "T2")`, else `None`).
- [ ] **Step 5: Run** the tests. Expected: PASS.

### Task 4: The log reader

**Files:**
- Modify: `monitoring/exporter.py`
- Test: `tests/test_exporter.py`

**Interfaces:**
- Consumes: `classify` (Task 3).
- Produces:
  - `DURATION_BUCKETS_S = (0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 10, 15, 20, 30, 60, 120)`
  - `class Histogram` with `observe(value_s: float) -> None` and attributes `counts: list[int]` (one per bucket, not
    cumulative), `total: int`, `sum_s: float`.
  - `class GatewayLog(db: Path, today: Callable[[], str] = utc_today)` with `poll() -> None` and these attributes, all
    derived from the whole file since construction: `present: bool`, `rows_read: int`, `read_errors: int`,
    `last_read_ts: Optional[float]` (epoch seconds of the last successful poll), `requests: Counter[tuple[str, str, str,
    str, str]]` keyed `(tier_served, success, error_class, route_reason, cache_status)` with nulls as `"none"` and
    success as `"1"`/`"0"`, `slo: Counter[tuple[str, str]]` keyed `(slo, result)`, `durations: dict[str, Histogram]` by
    tier, `failovers: Counter[str]` by tier, `failover_durations: Histogram`, `cost_hyp_usd: float`,
    `breaker: dict[str, str]` (`{"path": "closed", "account": "open"}`, empty until a row has a state),
    `last_row_ts: Optional[float]`, `quota_used_today: int`, `hyp_spend_usd_today: float`,
    `absorbed: dict[str, int]` (`log_errors`, `policy_errors`).
  - `utc_today() -> str` (`YYYY-MM-DD`), defined in the exporter: it does not import anything from `gateway/`.

- [ ] **Step 1: Write the failing tests**, on a database built from `gateway/schema.sql` in `tmp_path` with a writer
  helper `insert(db, **row)` (plain `sqlite3`, the test's own connection):
  - `test_counts_match_the_rows` (three rows: T1 success 120 ms; T2 after a T1 failure, `first_attempt_ok=0`,
    `failover_ms=400`, 900 ms; a 429 reject): `requests` has the three keys; `slo[("availability","good")] == 2`;
    `failovers["T2"] == 1`; `failover_durations.total == 1`.
  - `test_new_rows_are_read_once`: poll, insert one row, poll twice; `rows_read == 4` and every counter moved by one row.
  - `test_a_new_reader_rebuilds_the_same_totals` (restart): a second `GatewayLog` on the same file, polled once, equals
    the first's `requests`, `slo`, `cost_hyp_usd`.
  - `test_breaker_comes_from_the_newest_row_that_has_one`: rows with `path=closed,account=closed`, then
    `path=open,account=closed`, then a reject with `breaker_state` NULL; `breaker == {"path": "open", "account": "closed"}`.
  - `test_quota_is_today_only` (Review focus 3): `quota_state` row for `2026-12-13` with 39 calls, reader with
    `today=lambda: "2026-12-14"` gives `quota_used_today == 0`; add a row for today with 5 calls and 0.0001 USD, poll,
    `quota_used_today == 5`.
  - `test_rows_full_of_nulls_are_counted_without_crashing` (Review focus 2): a reject row with every nullable column NULL
    is in `requests` under `("none", "0", "rate_limited", "none", "NA")` and adds nothing to any histogram.
  - `test_absorbed_errors_sum_all_runs` and `test_old_schema_without_counters_reads_zero` (Review focus 1: drop the
    `counters` table first).
  - `test_missing_file_is_not_an_error`: reader on a path that does not exist: `present is False`, `read_errors == 0`;
    create the database, poll, `present is True`.
  - `test_the_file_is_opened_read_only_and_left_unchanged`: SHA-256 and `st_mtime_ns` of the file are the same before and
    after three polls; and `GatewayLog`'s connection string ends in `?mode=ro` (assert via a module constant or by
    monkeypatching `sqlite3.connect` to record its argument).
  - `test_a_failed_read_keeps_the_last_values`: monkeypatch the connection to raise `sqlite3.OperationalError` on the
    next poll: `read_errors == 1`, counters unchanged, `last_read_ts` unchanged.
- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_exporter.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement `GatewayLog.poll`.** One connection per poll, closed at the end. Rows:
  `SELECT rowid, * FROM requests WHERE rowid > ? ORDER BY rowid` with `row_factory = sqlite3.Row`. Quota:
  `SELECT upstream_calls, hyp_spend_usd FROM quota_state WHERE day_utc = ?`. Absorbed: `SELECT name, SUM(value) FROM
  counters GROUP BY name`, treating "no such table" as zeros. Breaker: parse `"path=open,account=closed"` with
  `dict(part.split("=") for part in s.split(","))`. `last_row_ts` from `ts_utc` (`datetime.fromisoformat`, the `Z` form
  the gateway writes). A missing file sets `present = False` and returns without counting an error.
- [ ] **Step 4: Run** the tests. Expected: PASS.

### Task 5: Metrics endpoint, liveness probe and the exporter command

**Files:**
- Modify: `monitoring/exporter.py`
- Test: `tests/test_exporter.py`

**Interfaces:**
- Consumes: `GatewayLog`, `Histogram`, `DURATION_BUCKETS_S` (Task 4).
- Produces:
  - `probe_gateway(url: str, timeout_s: float = 1.0) -> bool` (`url` like `http://127.0.0.1:4000`; GETs
    `/health/liveliness`; any exception or non-2xx is `False`).
  - `class GatewayCollector(log: GatewayLog, probe: Optional[Callable[[], bool]], daily_cap: int, info: dict[str, str])`,
    a `prometheus_client` custom collector whose `collect()` calls `log.poll()` and the probe, then yields the metric
    families of spec §7.2 and §7.3 with exactly those names and labels (`gateway_up` and `gateway_seen_up` only when
    `probe` is not `None`; `gateway_seen_up` latches to 1).
  - `main(argv: Optional[list[str]] = None) -> int` with `--db PATH` (required), `--gateway-url URL` (default empty = no
    probe), `--daily-cap INT` (required), `--port INT` (default 9108), `--mode`, `--run-id` (info labels; `db` label is
    the file name only).

- [ ] **Step 1: Write the failing tests:**
  - `test_exposition_has_every_metric_of_the_spec`: register a `GatewayCollector` on a fresh
    `prometheus_client.CollectorRegistry`, render with `generate_latest`, and assert each of these names appears:
    `gateway_requests_total`, `gateway_slo_events_total`, `gateway_request_duration_seconds_bucket`,
    `gateway_failovers_total`, `gateway_failover_duration_seconds_bucket`, `gateway_breaker_state`,
    `gateway_last_row_timestamp_seconds`, `gateway_quota_used_today`, `gateway_quota_daily_cap`,
    `gateway_hyp_spend_usd_today`, `gateway_cost_hyp_usd_total`, `gateway_absorbed_errors_total`, `gateway_up`,
    `gateway_seen_up`, `gateway_log_present`, `gateway_exporter_read_errors_total`,
    `gateway_exporter_last_read_timestamp_seconds`, `gateway_exporter_rows_read_total`, `gateway_exporter_info`.
  - `test_histogram_buckets_are_cumulative_and_include_5_seconds`: rows of 4.9 s and 5.0 s and 5.1 s give
    `le="5.0"` count 2 and `le="+Inf"` count 3.
  - `test_breaker_gauge_has_one_state_per_breaker`: three samples per breaker, exactly one with value 1.
  - `test_seen_up_latches`: probe returns True, then False: second scrape has `gateway_up 0.0` and `gateway_seen_up 1.0`;
    with a probe that was never True, `gateway_seen_up 0.0`.
  - `test_no_probe_means_no_gateway_up_series`: `probe=None` → neither `gateway_up` nor `gateway_seen_up` is exposed.
  - `test_info_label_holds_the_file_name_not_the_path`.
  - `test_probe_gateway_against_a_local_stub`: a `ThreadingHTTPServer` on 127.0.0.1 port 0 answering 200 on
    `/health/liveliness` → True; after `shutdown()` → False; a stub answering 500 → False.
- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_exporter.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** with `prometheus_client.core` metric families (`CounterMetricFamily`,
  `GaugeMetricFamily`, `HistogramMetricFamily` with cumulative buckets built from `Histogram.counts`). `main` builds a
  registry, registers the collector, calls `prometheus_client.start_http_server(port, addr="127.0.0.1",
  registry=registry)` and sleeps until interrupted.
- [ ] **Step 4: Run** the tests (PASS), then a smoke test by hand: on a copy of any `data\mock-*.db` in the scratch
  folder, `.\.venv\Scripts\python.exe monitoring\exporter.py --db <copy> --daily-cap 40`, then
  `Invoke-RestMethod http://127.0.0.1:9108/metrics` shows `gateway_requests_total`. Stop it with Ctrl+C.

### Task 6: Install the pinned binaries

**Files:**
- Create: `monitoring/versions.json`, `scripts/run_monitoring.ps1` (the `install` action only in this task)

**Interfaces:**
- Produces: `monitoring/versions.json`:
  `{"prometheus": {"version", "url", "file", "size_bytes", "sha256", "folder"}, "alertmanager": {...}, "grafana": {...}}`,
  values from spec §12.1; `folder` is the top folder inside the archive (`prometheus-3.13.7.windows-amd64`, …; read
  Grafana's from the archive listing). After install: `tools\prometheus\prometheus.exe` and `promtool.exe`,
  `tools\alertmanager\alertmanager.exe` and `amtool.exe`, optionally `tools\grafana\bin\grafana.exe`.

- [ ] **Step 1: Write `versions.json`** with the URLs, sizes and SHA-256 values of spec §12.1. Check each line still passes
  the secret scan (the key `sha256` is on the same line as the value).
- [ ] **Step 2: Implement `-Action install [-Grafana]`** in `run_monitoring.ps1`: `param` block in `run_gateway.ps1`'s
  style (`[ValidateSet('install','start','stop','status')] $Action`, plus the parameters of spec §12, used by later
  tasks); `$ErrorActionPreference = 'Stop'`; TLS 1.2; for each tool not yet in `tools\`: check that the archive size plus
  2 GB is free on the drive, download with `Invoke-WebRequest -OutFile` into `tools\.download\`, compare
  `(Get-FileHash -Algorithm SHA256).Hash` with the pinned value (case-insensitive), delete and `throw` on mismatch, unpack
  (`Expand-Archive` for `.zip`; `tar -xzf` for `.tar.gz`), move the top folder to `tools\<tool>`, delete the archive.
- [ ] **Step 3: Verify the mismatch path**: run install with a deliberately wrong hash in a scratch copy of
  `versions.json` (a `-Versions` parameter is **not** added; instead temporarily edit, run, restore, and confirm
  `git diff monitoring/versions.json` is empty). Expected: the download is deleted, the script stops with the mismatch.
- [ ] **Step 4: Run** `.\scripts\run_monitoring.ps1 -Action install` (Prometheus and Alertmanager only, about 144 MB).
  Expected: `tools\prometheus\promtool.exe --version` prints 3.13.7 and `tools\alertmanager\amtool.exe --version` prints
  0.35.1; `git status --short` shows no file under `tools\`.

### Task 7: Desktop notifier

**Files:**
- Create: `monitoring/desktop_notifier.py`
- Test: `tests/test_desktop_notifier.py`

**Interfaces:**
- Produces:
  - `toast_text(payload: dict) -> tuple[str, str]`: title `"FIRING: <alertname>"` or `"RESOLVED: <alertname>"`, with
    `" [DEMO]"` appended when `commonLabels.timescale == "demo"`; body the distinct `annotations.summary` values joined
    by `" | "`, at most 200 characters.
  - `show_toast(title: str, body: str, run: Callable = subprocess.run) -> bool`: runs `powershell.exe -NoProfile
    -NonInteractive -WindowStyle Hidden -Command TOAST_PS` with `env={**os.environ, "GW_TOAST_TITLE": title,
    "GW_TOAST_BODY": body}`; `True` on exit code 0.
  - `make_server(port: int, log_path: Path, show: Callable[[str, str], bool] = show_toast) -> ThreadingHTTPServer`:
    `POST /alertmanager` (JSON; 400 on a bad body), `GET /health` (200). Each POST appends one JSON line:
    `{"received_utc", "shown_utc", "status", "alertname", "timescale", "shown": bool}`.
  - `main(argv: Optional[list[str]] = None) -> int` with `--port 9109` and `--log PATH`.
- `TOAST_PS` (fixed text; the alert text only ever arrives through the two environment variables, and `CreateTextNode`
  keeps it text):

```powershell
$m=[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]
$x=$m::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t=$x.GetElementsByTagName('text')
[void]$t.Item(0).AppendChild($x.CreateTextNode($env:GW_TOAST_TITLE))
[void]$t.Item(1).AppendChild($x.CreateTextNode($env:GW_TOAST_BODY))
$m::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show([Windows.UI.Notifications.ToastNotification]::new($x))
```

- [ ] **Step 1: Write the failing tests:** firing and resolved payloads (a trimmed copy of Alertmanager's webhook JSON
  version 4); grouped payload with two alerts of one name gives one title and both summaries; `[DEMO]` suffix;
  `test_alert_text_never_reaches_the_command_line` (Review focus 5): with a fake `run` that records its arguments, a
  summary of ``'"; Remove-Item C:\x; $env:PATH `whoami` & <b>≤—'`` is absent from the argument list and present unchanged
  in `env["GW_TOAST_BODY"]`; `test_server_logs_one_line_per_post` (server on port 0, fake `show`); bad JSON gives 400 and
  no log line; `GET /health` gives 200.
- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_desktop_notifier.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** with `http.server.ThreadingHTTPServer` bound to `127.0.0.1`.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Prove the pop-up on this machine** ([TEST] in spec §10.3): `.\.venv\Scripts\python.exe -c "import sys;
  sys.path.insert(0,'monitoring'); import desktop_notifier as d; print(d.show_toast('FIRING: TestAlert [DEMO]', 'Text
  with <tags> & ≤ — \"quotes\"'))"` prints `True` and a toast appears with that exact text. If no toast appears, switch
  `TOAST_PS` to the `System.Windows.Forms.NotifyIcon` balloon (spec §10.3 fallback), keep the same environment-variable
  rule, and re-run this step.

### Task 8: Prometheus configuration, SLO and alert rules, rule tests

**Files:**
- Create: `monitoring/prometheus/prometheus-real.yml`, `prometheus-demo.yml`, `rules-real.yml`, `rules-demo.yml`,
  `monitoring/prometheus/tests/rules-real.test.yml`, `rules-demo.test.yml`
- Create: `tests/test_monitoring_config.py`
- Modify: `docs/runbook.md` (a new section `## 8. Alerts`, one `### <AlertName>` heading per alert: what it means, what to
  do; the old `## 7. Do not` stays last and is renumbered 9)

**Interfaces:**
- Consumes: the metric names of Task 5.
- Produces:
  - Rule groups named `gateway-real` and `gateway-demo` (the demo driver checks for `gateway-demo`).
  - Recording rules, label `slo` kept: `slo:bad_ratio:rate<W>` = bad ÷ all of `gateway_slo_events_total` over window
    `<W>`, and `slo:events:increase<W>`, for W in `5m 30m 1h 6h` (real) and `15s 1m 5m` (demo).
  - Alert names, severities and waits exactly as spec §9; every alert has labels `severity`, `timescale` (`real` or
    `demo`) and annotations `summary` (demo ones start with `[DEMO] `) and `runbook_url` =
    `https://github.com/dangodaniel80-web/llm-gateway/blob/main/docs/runbook.md#<alertname in lower case>`.
- Values (spec §8.1): budgets availability 0.01, latency 0.05, degraded 0.10; fast burn 14.4 on (1h and 5m) real, (1m and
  15s) demo; slow burn 6 on (6h and 30m) real, (5m and 1m) demo; minimum eligible events in the long window 10 real, 5
  demo; `CloudTiersDown` row age < 300 s real, 60 s demo; `ServingOnlyFromT3` window 5m real, 1m demo, at least 3 T3
  answers and none from T1 or T2 (use `or vector(0)` so a missing T1/T2 series counts as zero); `QuotaNearCap` at
  `>= 0.8 *` the cap; `GatewayDown` = `gateway_up == 0 and gateway_seen_up == 1`; `ExporterDown` =
  `up{job="gateway_exporter"} == 0`; `GatewayLogUnreadable` = present and last read older than 60 s real, 15 s demo;
  `GatewayAbsorbedErrors` = `increase(gateway_absorbed_errors_total[15m]) > 0`, demo `[1m]`.
- Prometheus files: scrape and evaluation interval 15 s real, 5 s demo; one job `gateway_exporter` at
  `127.0.0.1:9108`; Alertmanager at `127.0.0.1:9093`; `rule_files` relative to the config file.

- [ ] **Step 1: Write the failing pytest checks** in `tests/test_monitoring_config.py` (stdlib only; read the YAML files as
  text with a regex for `- alert: (\w+)` and `severity: (\w+)`):
  - `test_both_time_scales_define_the_same_alerts_with_the_same_severities`.
  - `test_every_alert_of_the_spec_exists` (the twelve names of spec §9).
  - `test_every_runbook_link_has_a_heading` (each `#anchor` matches a `### Name` in `docs/runbook.md`, compared in lower
    case).
  - `test_promtool_accepts_configs_and_rules_and_passes_the_rule_tests`: skipped with the reason "run
    `run_monitoring.ps1 -Action install` first" when `tools\prometheus\promtool.exe` is missing; otherwise runs
    `promtool check config` on both Prometheus files, `promtool check rules` on both rule files and `promtool test rules`
    on both test files, each exit code 0.
- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_monitoring_config.py -q`. Expected: FAIL.
- [ ] **Step 3: Write the rule unit tests first** (`rules-*.test.yml`): for **every alert in each time scale**, one
  `alert_rule_test` where it fires (with the exact labels and annotations expected) and one where it stays quiet. The
  quiet cases must include: SLO bad share just under each threshold; enough bad share but too few events (4 in demo, 9
  real); `CloudTiersDown` with an old last row; `ServingOnlyFromT3` with one T2 answer in the window; `GatewayDown` when
  `gateway_seen_up` is 0; `QuotaNearCap` at 31 of 40.
- [ ] **Step 4: Write the four YAML files** to make them pass.
- [ ] **Step 5: Write the runbook's alert section** (one heading per alert; meaning and action in a few lines each; links
  to troubleshooting where it exists).
- [ ] **Step 6: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_monitoring_config.py -q`. Expected: PASS, none
  skipped.

### Task 9: Alertmanager configuration and the launcher's start, stop and status

**Files:**
- Create: `monitoring/alertmanager/alertmanager.yml`, `alertmanager-desktop.yml`, `telegram.tmpl`
- Modify: `scripts/run_monitoring.ps1` (`start`, `stop`, `status`), `tests/test_monitoring_config.py`

**Interfaces:**
- Consumes: Tasks 5 to 8. `monitoring\runtime\` layout produced here: `telegram_bot_token`, `telegram_chat_id`,
  `pids.json` (`[{"name", "pid", "exe"}]`), `logs\<name>.out.log` and `.err.log`, `notifier.log`, `prometheus\<db file
  name>\`, `alertmanager\`, `grafana\`.
- Alertmanager values (spec §10.1): one receiver `phone-and-desktop` with `telegram_configs` (`bot_token_file:
  ../runtime/telegram_bot_token`, `chat_id_file: ../runtime/telegram_chat_id`, `send_resolved: true`, `parse_mode: ""`,
  `message` from template `gateway.telegram`) and `webhook_configs` (`url: http://127.0.0.1:9109/alertmanager`,
  `send_resolved: true`); `group_by: [alertname, timescale]`; 30s / 5m / 4h, demo child route
  `matchers: ['timescale="demo"']` with 5s / 30s / 1h; one inhibit rule: source `alertname=~"GatewayDown|ExporterDown"`,
  target `severity="warning"`, `equal: [timescale]`. `alertmanager-desktop.yml` is the same without `telegram_configs`.
- Telegram message (plain text): line 1 `FIRING` or `RESOLVED`, the alert name, `(severity)`, `[DEMO]` when it applies;
  line 2 the summary; line 3 the runbook link.

- [ ] **Step 1: Add the failing check** `test_amtool_accepts_both_alertmanager_files` to `tests/test_monitoring_config.py`:
  copies `monitoring\alertmanager\` to `tmp_path\alertmanager\`, writes made-up files `tmp_path\runtime\telegram_bot_token`
  and `telegram_chat_id` (values assembled at run time), runs `amtool check-config` on both copies; skipped like the
  promtool test when `amtool.exe` is missing.
- [ ] **Step 2: Run it.** Expected: FAIL. **Step 3: Write the three files.** **Step 4: Run it.** Expected: PASS.
- [ ] **Step 5: Implement `-Action start`** (spec §12): validate `-RunId` with the launcher's pattern or require `-Real`;
  derive the database path; read `-DailyCap` from the shell, then `.env` (with `-Real`), then `.env.example`; refuse if
  `pids.json` lists a live process or a port of §6 is already listening (`Get-NetTCPConnection -State Listen`); unless
  `-NoTelegram`, read the two Telegram values from `.env` without printing them, write each file with
  `[IO.File]::WriteAllText` (no newline) and restrict it with `icacls <file> /inheritance:r /grant:r "${env:USERNAME}:F"`;
  start, each with `Start-Process -WindowStyle Hidden -PassThru` and both output streams redirected to
  `monitoring\runtime\logs\`: the exporter (`--gateway-url http://127.0.0.1:<GatewayPort>`, or none when `-GatewayPort 0`),
  the notifier, Alertmanager (`--config.file`, `--storage.path`, `--web.listen-address=127.0.0.1:9093`,
  `--cluster.listen-address=`), Prometheus (`--config.file` for the time scale, `--storage.tsdb.path` per database,
  `--storage.tsdb.retention.time=31d`, `--web.listen-address=127.0.0.1:9090`), and with `-Grafana` Grafana
  (`server --homepath tools\grafana --config monitoring\grafana\grafana.ini`, `GF_PATHS_*` set to `monitoring\runtime\grafana`
  and `monitoring\grafana\provisioning`). Write `pids.json`, then wait up to 60 s for `/-/ready` (Prometheus,
  Alertmanager), `/metrics` (exporter), `/health` (notifier) and `/api/health` (Grafana); print the URLs.
- [ ] **Step 6: Implement `-Action stop`** (Review focus 4): for each entry of `pids.json`, stop it with
  `taskkill /F /T /PID` **only if** a process with that id exists and its executable path equals the recorded `exe`;
  otherwise say it was already gone. Delete the two Telegram files and `pids.json`.
- [ ] **Step 7: Implement `-Action status`**: per component, running (by recorded id and path), ready (the endpoints of
  step 5), working set in MB; the active alerts from `http://127.0.0.1:9093/api/v2/alerts?active=true` (name, severity,
  since); the age of the newest row from the exporter's `gateway_last_row_timestamp_seconds`.
- [ ] **Step 8: Verify by hand,** with no gateway running: `start -RunId mon-check-001 -Timescale demo -NoTelegram
  -GatewayPort 0` (the database does not exist); `status` shows all four parts ready and no alert;
  `Get-NetTCPConnection -State Listen` shows 9090, 9093, 9108, 9109 on `127.0.0.1` only and nothing on 9094; `stop` ends
  all four; a second `stop` says they were already gone. Then edit `pids.json` before a `stop` so one entry carries the
  id of a running `notepad.exe` with the recorded `exe` of the exporter: `stop` must leave `notepad.exe` running.
- [ ] **Step 9: Verify Telegram once:** `start -RunId mon-check-002 -Timescale demo -GatewayPort 0`; confirm the two files
  exist and that `icacls` shows only the current user; send one test alert with `amtool alert add TelegramCheck
  severity=warning timescale=demo summary="[DEMO] Telegram check" --alertmanager.url=http://127.0.0.1:9093`; expected: a
  message on the phone and a pop-up, and `alertmanager_notifications_failed_total{integration="telegram"}` stays 0.
  `stop`; the two files are gone. Then search `monitoring\runtime\logs\` for the first 10 characters of the token read
  from the file **before** stop (in memory, not printed): no match.

### Task 10: Grafana dashboard (optional part)

**Files:**
- Create: `monitoring/grafana/grafana.ini`, `monitoring/grafana/provisioning/datasources/prometheus.yml`,
  `monitoring/grafana/provisioning/dashboards/gateway.yml`, `monitoring/grafana/dashboards/gateway.json`
- Modify: `tests/test_monitoring_config.py`

**Interfaces:**
- Data source uid `gateway-prometheus`, URL `http://127.0.0.1:9090`. Dashboard uid `llm-gateway`, title
  "LLM Gateway". Panels exactly as spec §11.
- `grafana.ini`: `[server] http_addr = 127.0.0.1`, `http_port = 3000`; `[auth.anonymous] enabled = true`,
  `org_role = Viewer`; `[auth] disable_login_form = true`; `[analytics] reporting_enabled = false`,
  `check_for_updates = false`, `check_for_plugin_updates = false`; `[news] news_feed_enabled = false`.

- [ ] **Step 1: Failing check** `test_dashboard_queries_use_only_known_metrics`: parse `gateway.json`, collect every
  `expr`, and assert each identifier matching `gateway_\w+|slo:\w+|up` is a metric of Task 5's list or a recording rule of
  Task 8. Run: FAIL (no file).
- [ ] **Step 2: Write the four files.** Run the check: PASS.
- [ ] **Step 3: Load it once in Grafana, only with the owner's yes** (Grafana is a 474 MB download on a disk with about
  5.8 GB free): `install -Grafana`, `start -RunId mon-check-003 -Timescale demo -NoTelegram -GatewayPort 0 -Grafana`, open
  `http://127.0.0.1:3000/d/llm-gateway` in the Browser pane: the dashboard loads with no panel error. `stop`. Without the
  owner's yes, record in the final report that the dashboard was checked only by the test above.

### Task 11: The demo driver (scenario A1)

**Files:**
- Modify: `harness/faults.py` (`Gateway(..., port: Optional[int] = None)`; `None` keeps `free_port()`)
- Create: `harness/demo_alerts.py`
- Test: `tests/test_harness_faults.py`, `tests/test_demo_alerts.py`

**Interfaces:**
- Consumes: `faults.MockUpstream(seed, hang_s)`, `faults.Gateway`, `faults.RamWatch`, `faults.quota_calls`,
  `faults.wait_for_rows`, `client.load_prompts`, `client.send`, `client.master_key`, `report.read_rows`,
  `report.attempts_of`, `scenarios.Check`.
- Produces (pure, unit-tested):
  - `PHASES: tuple[DemoPhase, ...]`, `DemoPhase(name: str, start_s: int, faults: tuple, expect: frozenset[str])`:
    `healthy` 0 s, no fault, expects nothing; `t1-hang` 120 s, `(("t1", "hang", None),)`, expects
    `{"LatencyFastBurn", "LatencySlowBurn"}`; `cloud-down` 360 s, `(("t1","503",None), ("t2","503",None))`, expects
    `{"CloudTiersDown", "ServingOnlyFromT3", "DegradedSlowBurn"}`; `recovered` 660 s, `(("t1","ok",None),
    ("t2","ok",None))`, expects nothing new. End: all fired alerts resolved, or 1,020 s. (Spec §16's table is updated to
    these times: the cloud-down phase is 5 minutes so the degraded slow burn's 5-minute window can reach 60%.)
  - `transitions(polls: list[tuple[float, frozenset[str]]]) -> dict[str, dict[str, Optional[float]]]`:
    per alert name, `{"fired_s": first poll that shows it, "resolved_s": first later poll without it}`.
  - `rises(polls: list[tuple[float, float]]) -> list[float]`: the poll times at which a counter went up.
  - `popups(log_lines: list[dict], start_utc: datetime) -> list[dict]`: notifier log lines turned into
    `{"alertname", "status", "shown_s"}` relative to the run start.
  - `judge(t: dict, phases: tuple, telegram_failed: int, popup_lines: list[dict], mock_counts: dict,
    log_attempts: dict, real_today_before: Optional[int], real_today_after: Optional[int]) -> list[Check]`: the checks of
    spec §16 (nothing fires in `healthy`; each expected alert fires inside its phase and resolves before the end; no
    alert outside the expected set; zero failed Telegram sends; a FIRING and a RESOLVED pop-up line per expected alert;
    mock T1 and T2 totals equal the T1 and T2 attempts in the log; `data\real.db`'s count for today unchanged, or absent
    both times).
- Runner (`main(argv)`, `--run-id` required, refuses an id already in `data\` or `results\`): checks that
  `GET http://127.0.0.1:9090/api/v1/rules` holds a group `gateway-demo` and that the notifier answers; starts a
  `MockUpstream(seed=1, hang_s=30)` for T1/T2 and one for T3; starts `Gateway("mock", run_id, t1, t2, env, port=4000)` with
  `env = {**faults.GUARDS_OFF, "T3_MODEL": "openai/mock-t3", "T3_API_BASE": mock3.base("t1")}`; sends one request every
  2 s from a `ThreadPoolExecutor(16)` (scenario label = phase name, `max_tokens=32`, timeout 300 s); a poller thread every
  1 s records Prometheus `/api/v1/alerts` (firing names with `timescale="demo"`), Alertmanager `/metrics`
  (`alertmanager_notifications_total` and `alertmanager_notifications_failed_total` for `integration="telegram"` and
  `"webhook"`); a sampler every 5 s records the working set of each process in `monitoring\runtime\pids.json` (`ctypes`
  `OpenProcess` + `K32GetProcessMemoryInfo`, standard library) and `faults.memory_mb()`; a `RamWatch(512)` stops the run
  as "not completed" like the scenarios do. At the end: `POST http://127.0.0.1:9093/api/v2/silences` for
  `alertname="GatewayDown", timescale="demo"`, 10 minutes, comment "A1 planned stop"; stop the gateway and both mocks;
  write `results/<run_id>/run.json`, `verdict.json` (checks plus `measured`: the timeline, Telegram and pop-up times, RAM
  peak and mean per process, minimum available RAM) and `client.jsonl`; run `report.main` for `summary.json`; print the
  timeline.

- [ ] **Step 1: Failing test** `test_gateway_takes_a_fixed_port` in `tests/test_harness_faults.py` (constructs nothing:
  checks `inspect.signature(faults.Gateway).parameters["port"].default is None`), and the pure tests in
  `tests/test_demo_alerts.py`: `transitions` on a hand-built poll list (an alert that fires at 130 s and resolves at
  700 s; one that never resolves has `resolved_s` None); `rises` on `[(0,0),(1,0),(2,1),(3,1),(4,3)]` gives `[2, 4]`;
  `judge` passes on a timeline that meets every expectation and fails, naming the check, for: an alert during `healthy`,
  an expected alert that never fired, one that never resolved, a failed Telegram send, a missing RESOLVED pop-up, mock
  counts that differ from the log, a changed real.db count.
- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest tests/test_harness_faults.py tests/test_demo_alerts.py -q`.
  Expected: FAIL.
- [ ] **Step 3: Implement** the `port` parameter and `demo_alerts.py`.
- [ ] **Step 4: Run** the tests. Expected: PASS. Then update spec §16's phase table to the times above.

### Task 12: Run A1, measured (`a1-mock-001`)

- [ ] **Step 1:** Close heavy apps; note available RAM with `faults.memory_mb()`. Confirm no gateway runs on 4000.
- [ ] **Step 2:** `.\scripts\run_monitoring.ps1 -Action start -RunId a1-mock-001 -Timescale demo -DailyCap 100000`
  (Telegram on, no Grafana, no screen recorder).
- [ ] **Step 3:** `.\.venv\Scripts\python.exe harness\demo_alerts.py --run-id a1-mock-001` (in the background; about 17
  minutes). Watch for pop-ups.
- [ ] **Step 4:** `.\scripts\run_monitoring.ps1 -Action stop`. Read `results\a1-mock-001\verdict.json`: every check and
  every measured interval. Whatever failed stays failed and is published as such.
- [ ] **Step 5:** Confirm the secret scan still passes and `git status --short` shows no file under `data\`, `tools\` or
  `monitoring\runtime\`.

### Task 13: Documents

**Files:**
- Create: `docs/incident-002.md`, `docs/amendment-m10.md`
- Modify: `README.md`, `docs/runbook.md`, `docs/architecture.md`, `docs/results.md`, `docs/case-study.md`, `docs/PRD.md`,
  `docs/TRD.md`, `Agents.md` (local, untracked)

- [ ] **Step 1: `amendment-m10.md`:** the four rows of spec §17, approved 2026-12-14; apply them: PRD non-goal line; TRD §8
  availability row and NFR-7; architecture §1 (a second diagram, spec §6), §2 (component rows), §9 (layout), §11
  (processes and ports), §12 (decisions D18 onward: exporter over the log, Prometheus and Alertmanager, Telegram by file,
  toast by environment variable, two time scales), and D10's wording.
- [ ] **Step 2: `incident-002.md`:** the incident-001 template (summary, timeline, impact, detection, mitigation,
  lessons) for `a1-mock-001`; detection times from `verdict.json`; phone arrival "not measured in this run" (it comes from
  the recorded run). Mock label and run id on every number.
- [ ] **Step 3: `runbook.md`:** in §1, installing the monitoring and the Telegram setup (`scripts\telegram_setup.bat`,
  what it does, that it bypasses the execution policy for that one run only); a new "Monitor and alert" section: start,
  status, stop, the demo, the order "monitoring first, then the gateway; stop the monitoring before a planned gateway
  stop"; troubleshooting rows: no pop-up (Focus Assist, the fallback), Telegram send failed (`status` and the
  Alertmanager log), a port already in use.
- [ ] **Step 4: `results.md`, `README.md`, `case-study.md`:** a "Monitoring (mock)" table in `results.md`'s style; in the
  README a results row, the documents rows (spec, plan, incident-002, amendment-m10) and the status line; in the case
  study, the "no alerting" limit replaced by what now exists and what it still cannot see (spec §19).
- [ ] **Step 5: `Agents.md`** (local): stack row for monitoring, third-party deps, the commands, the folder map,
  `monitoring` in the syntax-check folders.
- [ ] **Step 6: Mermaid:** render every changed diagram in the Browser pane (Mermaid from cdnjs in a scratch page) with no
  error.

### Task 14: Final checks and hand-over

- [ ] **Step 1:** `.\.venv\Scripts\python.exe -m pytest tests -q` (PASS, with the promtool and amtool tests not skipped).
- [ ] **Step 2:** `.\.venv\Scripts\python.exe -m compileall -q gateway harness scripts mock_upstream tests monitoring`.
- [ ] **Step 3:** `.\.venv\Scripts\python.exe scripts/check_secrets.py` and `sh scripts/hooks/pre-commit` (both PASS);
  `git ls-files` lists nothing under `data/`, `tools/`, `monitoring/runtime/` and no `.env`.
- [ ] **Step 4:** `git diff --stat -- gateway` is empty.
- [ ] **Step 5:** Write the owner's 2-minute recording script (the recorded run `a1-mock-002` with the phone, spec §16)
  and ask once whether to commit, listing the files.
