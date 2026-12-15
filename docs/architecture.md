# Architecture: Multi-Provider LLM Gateway

Status: APPROVED 2026-12-07 · Implements: [PRD.md](PRD.md) and [TRD.md](TRD.md)
Evidence tags as in the TRD: **[V]** read in official docs, **[INF]** inferred, **[TEST S#]** proven by live spike S# (TRD §11). All 7 Mermaid diagrams of the project (6 here, 1 in the implementation plan) rendered without errors in Mermaid 12.4.1 on 2026-12-07 (Milestone 1; see spikes.md §6). GitHub's bundled Mermaid version may differ, so check the diagrams again on GitHub before publishing.

## 1. System overview

```mermaid
flowchart LR
    subgraph LAPTOP["Windows laptop (local)"]
        C["Client or harness"]
        subgraph GW["Gateway endpoint 127.0.0.1:4000"]
            LP["LiteLLM Proxy<br/>1 worker, master key"]
            PP["Policy plugin<br/>gateway_hooks.py + gateway_core.py"]
        end
        DB[("SQLite<br/>data/real.db or data/mock-*.db")]
        OL["Ollama 127.0.0.1:11434<br/>T3: qwen2.5-coder:1.5b"]
        MK["Mock upstream 127.0.0.1:9100<br/>test mode only"]
    end
    subgraph CLOUD["Cloud"]
        CF["Cloudflare AI Gateway<br/>auth, rate limit, cache, analytics"]
        OR["OpenRouter free models<br/>T1 model A, T2 model B"]
    end
    C -->|"POST /v1/chat/completions"| LP
    LP <--> PP
    PP -->|"one row per request"| DB
    LP -->|"T1, T2 (real mode)"| CF
    CF -->|"cache MISS"| OR
    LP -->|"T3"| OL
    LP -.->|"T1, T2 (mock mode)"| MK
```

Solid lines are the production path; the dotted line exists only in mock (test) mode. Everything except Cloudflare and OpenRouter runs on one laptop, bound to loopback.

**Monitoring (Milestone 10, amendment M10).** Beside the gateway, never inside it: the exporter reads the same SQLite file read-only, and the only call it makes to the gateway is the liveness check. Details: [monitoring-spec.md](monitoring-spec.md).

```mermaid
flowchart LR
    subgraph LAPTOP["Windows laptop, every port on 127.0.0.1"]
        GW["Gateway :4000<br/>unchanged"] -->|"one row per request"| DB[("SQLite<br/>real.db or mock-RUNID.db")]
        EX["Exporter :9108<br/>monitoring/exporter.py"] -->|"read-only"| DB
        EX -.->|"GET /health/liveliness"| GW
        PR["Prometheus :9090<br/>SLO and alert rules"] -->|"scrape"| EX
        PR -->|"firing and resolved"| AM["Alertmanager :9093"]
        AM -->|"webhook"| NT["Desktop notifier :9109"]
        NT --> POP["Windows pop-up"]
        GF["Grafana :3000<br/>optional"] -->|"queries"| PR
    end
    AM -->|"Telegram Bot API, HTTPS"| TG["Telegram"] --> PH["Phone"]
```

## 2. Components and their jobs

| Component | Job | Technology | Where | Files |
|---|---|---|---|---|
| Client / harness | Send requests, record timings and response headers, inject faults, write results | Python standard library | local | `harness/` |
| Gateway endpoint | OpenAI-compatible API, master-key auth, tier chain, per-tier timeouts | LiteLLM Proxy, version pinned at install (1.112.2 on PyPI 2026-12-04) | `127.0.0.1:4000` | `gateway/config.yaml` |
| Policy plugin | Validate, client rate limit, circuit breaker, quota and budget guards, route around failing tiers, per-request log, response headers | Python `CustomLogger` subclass loaded by LiteLLM | inside the LiteLLM process | `gateway/gateway_hooks.py`, `gateway/gateway_core.py` |
| SQLite store | Request log and quota counters | stdlib `sqlite3`, WAL mode, one writer thread | `data/real.db`, `data/mock-*.db` | `gateway/schema.sql` |
| Cloudflare AI Gateway | Gateway auth, upstream rate limit, exact-match cache, analytics, logs | Cloudflare Free plan | cloud | dashboard steps + `scripts/cf_setup.py` |
| OpenRouter | Free-model inference for T1 and T2 | Cloud API | cloud | n/a |
| Ollama | Local inference for T3 | Ollama for Windows | `127.0.0.1:11434` | `scripts/setup_ollama.ps1` |
| Mock upstream | Fake OpenRouter with per-tier fault injection (T1 and T2 on separate paths) | stdlib `http.server` | `127.0.0.1:9100` | `mock_upstream/server.py` |
| Report script | SLO tables (TRD §8) from the SQLite log | stdlib | local | `scripts/report.py` |
| Secret scanner | Fail a commit that contains secrets | stdlib | local | `scripts/check_secrets.py` |
| Launchers | Start gateway, mock and Ollama with the right environment | PowerShell | local | `scripts/*.ps1` |
| Exporter (M10) | Turn the log into metrics: tiers, SLO events, latency, failovers, breakers, quota; its own health and the gateway's liveness | Python + `prometheus-client` | `127.0.0.1:9108` | `monitoring/exporter.py` |
| Prometheus (M10) | Scrape, keep 31 days, evaluate SLO and alert rules (a real and a demo time scale) | Prometheus 3.13.7 (LTS) | `127.0.0.1:9090` | `monitoring/prometheus/` |
| Alertmanager (M10) | Group alerts, send firing and resolved notifications to Telegram and the notifier | Alertmanager 0.35.1 | `127.0.0.1:9093` | `monitoring/alertmanager/` |
| Desktop notifier (M10) | Show Alertmanager's notifications as Windows pop-ups | stdlib + Windows' toast API | `127.0.0.1:9109` | `monitoring/desktop_notifier.py` |
| Dashboard (M10, optional) | SLO status, error budget, tier mix, latency, failovers, breakers, quota | Grafana OSS 13.3.3 | `127.0.0.1:3000` | `monitoring/grafana/` |
| Monitoring launcher (M10) | Install (pinned, SHA-256 checked), start, stop, status | PowerShell | local | `scripts/run_monitoring.ps1` |

## 3. Request flow end to end

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant G as LiteLLM + policy plugin
    participant CF as Cloudflare AI Gateway
    participant OR as OpenRouter
    participant DB as SQLite
    C->>G: POST /v1/chat/completions (model gateway-default)
    G->>G: pre-call hook: validate, rate limit, breaker, quota, budget
    alt rejected (invalid or rate limited)
        G-->>C: 400 or 429, logged, no upstream call
    else routed to T1
        G->>CF: POST /openrouter (cf-aig headers, OpenRouter key)
        alt cache HIT
            CF-->>G: 200 (cf-aig-cache-status HIT)
        else cache MISS
            CF->>OR: forward request
            OR-->>CF: 200 completion
            CF-->>G: 200 (cf-aig-cache-status MISS)
        end
        G->>G: post-call hook: tokens, cost, tier, timings
        G->>DB: enqueue row
        G-->>C: 200 with x-gateway headers
    end
```

Steps, real mode, healthy path:

1. **Client** sends `POST /v1/chat/completions` with `Authorization: Bearer <master key>`, model `gateway-default`, and optional `x-client-id`, `x-run-id`, `x-scenario`, `x-gateway-skip-cache`.
2. **LiteLLM** checks the master key. A bad key returns 401 *before any hook runs*, so that request is not in the SQLite log (known gap; the completeness metric counts authenticated requests only).
3. **Pre-call hook** creates `request_id`, starts the timer, validates the body and clamps `max_tokens` (FR-10), applies the client limit (C1, may return 429), then asks the breaker, quota guard and budget guard whether to route around T1/T2. If so it rewrites the model to `gateway-t3` and records `route_reason`. It also injects `cf-aig-metadata` (run id, scenario), maps `x-gateway-skip-cache` to `cf-aig-skip-cache`, and sets `cf-aig-max-attempts: 1` (mechanisms **[TEST S3, S5]**).
4. **LiteLLM router** calls the T1 deployment: HTTPS to `…/{account}/{gateway}/openrouter` with the OpenRouter key and `cf-aig-authorization`.
5. **Cloudflare** authenticates, applies the 15/60 s limit (C2), checks the cache. HIT returns the stored answer, with no OpenRouter call. MISS forwards to OpenRouter and stores the answer.
6. **LiteLLM** returns the result; the three deployment hooks (§6) append one entry to the request's attempt list per attempt. In mock mode they all run before the post-call hook (amendment A2, spike S3 [mock]; real-path order still **[TEST S3]**), and finalization (§6) keeps a guard in case one is late.
7. **Post-call hook** computes `total_ms`, `serving_attempt_ms`, `failover_ms`, tokens, `cost_actual_usd` (0), `cost_hyp_usd`, cache status, updates the quota counter and breaker, and enqueues one row.
8. **Writer thread** inserts the row into SQLite and upserts `quota_state`.
9. **Response** returns to the client with `x-gateway-request-id`, `x-gateway-tier`, `x-gateway-failover-reason`.

## 4. Failover paths

### 4.1 Decision flow

```mermaid
flowchart TD
    A["Request arrives"] --> V{"Valid and under<br/>client rate limit?"}
    V -->|"no"| R["Reject 400 or 429<br/>logged, no upstream call"]
    V -->|"yes"| G{"Breaker open, quota cap<br/>or budget exceeded?"}
    G -->|"yes: routed around"| T3["T3: Ollama qwen2.5-coder:1.5b"]
    G -->|"no"| T1["T1: OpenRouter model A via Cloudflare"]
    T1 -->|"success"| OK["200 to client"]
    T1 -->|"error or timeout"| T2["T2: OpenRouter model B via Cloudflare"]
    T2 -->|"success"| OK
    T2 -->|"error or timeout"| BR["Open breaker: account or path<br/>by error class, then continue"]
    BR --> T3
    T3 -->|"success"| OK
    T3 -->|"error or timeout"| ERR["Clean JSON error: 502 or 504"]
```

Per-tier fault scope (TRD §4.2): T1 alone failing opens no breaker; T1 and T2 both failing in one request opens the `path` breaker; an account-level class (401/402/403, or a 429 that means our own limit; a provider-side 429 is model-level, A9) opens the `account` breaker.

### 4.2 Timeline of a cloud outage

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway (LiteLLM + plugin)
    participant CL as Cloudflare + OpenRouter
    participant OL as Ollama (T3)
    Note over G: breaker closed
    C->>G: request 1
    G->>CL: T1 attempt
    CL-->>G: error or timeout
    G->>CL: T2 attempt
    CL-->>G: error or timeout
    Note over G: both cloud tiers failed, breaker opens
    G->>OL: T3 attempt
    OL-->>G: completion
    G-->>C: 200 (tier T3, failover_ms = cloud failure time)
    C->>G: request 2
    Note over G: breaker open, routed around, no cloud call
    G->>OL: T3 attempt
    OL-->>G: completion
    G-->>C: 200 (tier T3, routed_around)
    Note over G: after BREAKER_S the next request probes T1
```

### 4.3 Circuit breaker states

```mermaid
stateDiagram-v2
    [*] --> Closed
    Closed --> Open: classified failure or both cloud tiers fail
    Open --> HalfOpen: BREAKER_S elapsed
    HalfOpen --> Closed: probe request succeeds
    HalfOpen --> Open: probe request fails
```

Two independent breakers, `path` and `account`. While either is open the plugin routes to T3, so no OpenRouter quota is used.

## 5. Interfaces

**Request** (OpenAI chat-completions, non-streaming):

| Header | Required | Purpose |
|---|---|---|
| `Authorization: Bearer <LITELLM_MASTER_KEY>` | yes | Gateway auth |
| `x-client-id` | no | Rate-limit key (default: hash of the key) |
| `x-run-id`, `x-scenario` | no | Tag rows and Cloudflare metadata **[TEST S3]** |
| `x-gateway-skip-cache: true` | no | Becomes `cf-aig-skip-cache: true` **[TEST S3]** |

**Response headers added by the plugin:** `x-gateway-request-id`, `x-gateway-tier` (`T1|T2|T3`), `x-gateway-failover-reason` (empty when none). LiteLLM adds `x-litellm-*` headers **[V]**. Cache status is read from `llm_provider-cf-aig-cache-status` if present **[TEST S2]**.

**Gateway-generated errors:**

| Case | HTTP | `error.type` | Logged |
|---|---|---|---|
| Missing/invalid master key | 401 | LiteLLM's own | No (known gap) |
| Invalid request | 400 | `invalid_request` | Yes |
| Client rate limit | 429 + `Retry-After` | `rate_limited` | Yes, `intentional_reject=1` |
| All tiers failed, last failure a timeout | 504 | `gateway_timeout` | Yes |
| All tiers failed, other cause | 502 | `gateway_unavailable` | Yes |

Error body (amendment A1, observed in mock spike S3): LiteLLM wraps whatever the plugin raises, so the gateway's own `type`, `message` and `request_id` sit one level down: `{"error": {"message": "...", "type": "<LiteLLM's>", "param": null, "code": "<status>", "provider_specific_fields": {"error": {"type": "<the type in the table>", "message": "...", "request_id": "..."}}}}`. The outer `error.type` is LiteLLM's (`invalid_request_error`, `rate_limit_error`, `internal_server_error`); clients that need the gateway's type read the inner one. `x-gateway-request-id` is also on every response, error or not, so it is the stable way to find the row.

## 6. Policy plugin internals

Two files, so the logic is testable without LiteLLM. `gateway_hooks.py` adds its own directory to `sys.path` before importing `gateway_core` (LiteLLM loads the callback file from beside `config.yaml` **[V]**; sibling imports **[TEST S3]**).

**`gateway_core.py`** (standard library only; unit-tested with a fake clock):

| Item | Responsibility | TRD |
|---|---|---|
| `Settings.from_env()` | All plugin parameters with defaults | §4–6 |
| `SlidingWindowLimiter` | `allow(key) -> (ok, retry_after_s)`; used for C1 and the 15/min upstream cap | C1, C3 |
| `Breaker` | `closed/open/half-open`, `BREAKER_S`, probe handling | §4.4 |
| `QuotaGuard` | Daily counter (persisted) + per-minute window; counting rule of TRD §6 (A10: HTTP 200 that is not a cache HIT); reconciled with OpenRouter's `/api/v1/key` counter at startup and every 10 counted calls (`max(local, used)`); `check() -> reason or None` | C3 |
| `BudgetGuard` | Cumulative hypothetical spend vs `BUDGET_USD_DAILY` | C4 |
| `decide_route(quota, budget, path, account)` | Pre-call decision: quota, then budget, then the `path` breaker, then the `account` breaker; claims the half-open probe only when the request really goes upstream; any guard error returns `guard_error` (route to T3) | C3, C4, NFR-5 |
| `classify(status, exc, tier)` | Returns one of model, path, account, caller or local | §4.2 |
| `hyp_cost(...)` | Tokens × reference price | §8 |
| `Attempt` / `RequestRecord` | One try against one tier, and the final row (`apply_attempts` fills the derived fields); the in-flight dict lives in `gateway_hooks.py` | §7 |
| `Store` | Writer thread + queue; `put`, `upsert_quota`, `load_quota`, `count_policy_error`; failures counted in `log_errors`. Both counters are saved per run in the `counters` table (amendment B1), added to the stored value in the transaction of the next successful write (and once more at close). A count made while the file is unwritable waits for a good write and is lost if the process is killed first | NFR-5 |

**`gateway_hooks.py`**: `class GatewayHooks(CustomLogger)` and the instance `handler` named in `config.yaml` **[V]**.

| LiteLLM hook **[V]** | What the plugin does |
|---|---|
| `async_pre_call_hook` | Steps 3 above. Raises `HTTPException` to reject; may rewrite `data["model"]` **[TEST S3]** |
| `async_pre_call_deployment_hook` | Start the attempt timer. For T1 and T2 only, merge the Cloudflare headers (`cf-aig-metadata`, optional `cf-aig-skip-cache`) into the deployment's `extra_headers`; a hook-set `extra_headers` replaces the static ones, so the merge keeps `cf-aig-authorization` and `cf-aig-max-attempts` (F8) |
| `async_post_call_success_deployment_hook`, `async_post_call_failure_deployment_hook` | Per-attempt signal (amendment A2): append an attempt (tier, outcome, ms, reached-network, cache status); the success hook counts quota for an HTTP 200 that was not a cache HIT (A10) and, every 10 counted calls, reconciles with OpenRouter; the failure hook counts nothing. The log events are not used: `async_log_failure_event` fires once per request, not once per attempt (F9) |
| `async_post_call_success_hook` | Finalize and enqueue the row (after the attempts are in); update the breakers |
| `async_post_call_failure_hook` | Finalize the failed row; return the clean JSON error (502/504). A request the plugin already rejected (400, 429) also passes through here and is left alone |
| `async_post_call_response_headers_hook` | Add `x-gateway-*` headers (fires on success, rejections and failures) |

Every hook that fails open or degrades to T3 (the `except` branches in `gateway_hooks.py`) calls `_policy_error`, which counts it under the request's run id, or the process run id, or none (amendment B1); counting itself never raises.

In-flight state is a dict keyed by `request_id` (carried in LiteLLM request metadata, proven in mock mode, spike S3), with a periodic sweep so a lost event cannot leak memory. Guard errors degrade to T3 (NFR-5).

**Finalization.** The rows are finalized in the post-call hooks, after the deployment hooks have recorded the attempts (amendment A2). A guard remains: if an attempt is still open when the post-call hook runs, it waits up to 2 s (initial) for it; if it never closes, that attempt is recorded with outcome `unknown`, the row is still written, and `incomplete_rows` is incremented, so a request is never silently dropped from the log. The earlier design finalized on whichever came last of the post-call hook and a late log event; with the deployment hooks that case does not arise.

## 7. Data: SQLite schema

Real mode uses `data/real.db` (the quota counter must persist across restarts). Mock mode uses a fresh file per run, `data/mock-<run_id>.db`. The launcher sets the path in `GATEWAY_DB`. Fields follow TRD §7; five columns are added because TRD §8 metrics need them (`attempt_count`, `first_attempt_ok`, `upstream_calls`, `t3_cold`, `cf_log_id`). `attempts` is stored as JSON in `attempts_json`; the report script parses it in Python.

```sql
PRAGMA journal_mode = WAL;
PRAGMA user_version = 2;  -- 2 adds the counters table (amendment B1); version 1 files gain it on the next start

CREATE TABLE IF NOT EXISTS requests (
  request_id         TEXT PRIMARY KEY,
  ts_utc             TEXT    NOT NULL,                 -- ISO 8601 UTC, request start
  mode               TEXT    NOT NULL CHECK (mode IN ('mock','real')),
  run_id             TEXT,
  scenario           TEXT,
  client_id          TEXT,
  model_alias        TEXT,                             -- NULL if the request carried no model
  tier_served        TEXT    CHECK (tier_served IN ('T1','T2','T3')),  -- NULL when nothing served
  upstream_model     TEXT,
  http_status        INTEGER NOT NULL,
  success            INTEGER NOT NULL CHECK (success IN (0,1)),
  intentional_reject INTEGER NOT NULL DEFAULT 0 CHECK (intentional_reject IN (0,1)),
  error_class        TEXT,                             -- model|path|account|caller|local|rate_limited
  attempts_json      TEXT,                             -- [{"tier":"T1","outcome":"error_503","ms":412,"reached_network":1}]
  attempt_count      INTEGER NOT NULL DEFAULT 0,
  first_attempt_ok   INTEGER CHECK (first_attempt_ok IN (0,1)),  -- NULL if routed around or rejected
  upstream_calls     INTEGER NOT NULL DEFAULT 0,       -- T1/T2 attempts that returned HTTP 200, minus cache HITs (A10)
  failover_reason    TEXT,
  routed_around      INTEGER NOT NULL DEFAULT 0 CHECK (routed_around IN (0,1)),
  route_reason       TEXT,                             -- breaker_path|breaker_account|quota_cap|quota_rpm|budget|guard_error
  total_ms           INTEGER,
  serving_attempt_ms INTEGER,
  failover_ms        INTEGER,
  t3_cold            INTEGER CHECK (t3_cold IN (0,1)),
  cache_status       TEXT    NOT NULL DEFAULT 'NA'
                     CHECK (cache_status IN ('HIT','MISS','SKIP','NA','UNKNOWN')),
  prompt_tokens      INTEGER,
  completion_tokens  INTEGER,
  cost_actual_usd    REAL    NOT NULL DEFAULT 0,       -- 0 by definition (free models, Ollama)
  cost_hyp_usd       REAL    NOT NULL DEFAULT 0,       -- hypothetical, reference price
  quota_used_after   INTEGER,
  breaker_state      TEXT,                             -- e.g. 'path=closed,account=open'
  prompt_hash        TEXT,                             -- SHA-256 of the prompt, never the text
  cf_log_id          TEXT,                             -- cf-aig-log-id when visible
  log_version        INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_requests_run    ON requests (run_id, scenario);
CREATE INDEX IF NOT EXISTS idx_requests_ts     ON requests (ts_utc);
CREATE INDEX IF NOT EXISTS idx_requests_prompt ON requests (prompt_hash);

CREATE TABLE IF NOT EXISTS quota_state (
  day_utc        TEXT PRIMARY KEY,                     -- 'YYYY-MM-DD'
  upstream_calls INTEGER NOT NULL DEFAULT 0,
  hyp_spend_usd  REAL    NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS counters (                    -- NFR-5: errors the gateway absorbed, per run
  run_id TEXT    NOT NULL,                               -- '' when the error cannot be tied to a run
  name   TEXT    NOT NULL CHECK (name IN ('policy_errors','log_errors')),
  value  INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (run_id, name)
);
```

Rules: one writer thread, so no lock contention; each row commits as its own transaction, and the harness waits until `count(requests)` equals the requests it sent (10 s timeout) before stopping the gateway, because a Windows stop is a hard kill; the report script opens the file read-only; `data/` is git-ignored, and only `results/<run_id>/summary.json` is committed. The final DDL is verified by an in-memory test in Milestone 1.

## 8. Configuration and secrets

| File | Holds | Committed |
|---|---|---|
| `.env` | Secrets and identifiers (below) | **No** |
| `.env.example` | Same keys, placeholder values | Yes |
| `gateway/config.yaml` | Model list (T1/T2 via Cloudflare in real mode or the mock upstream in mock mode, T3 Ollama), `fallbacks`, timeouts, `num_retries: 0`, `disable_cooldowns: true`, callback registration. One file for both modes: the launcher's environment is the only difference (amendment A3) | Yes |
| `config/reference_price.json` | Named paid reference model, price per token, date, source | Yes |
| `config/cloudflare_gateway.json` | Desired Cloudflare gateway settings (cache TTL, rate limit, billing toggle) as the reference for the dashboard steps (there is no `cf_setup.py`) | Yes |

Secrets reach LiteLLM through `os.environ/VAR` references **[V]**. The YAML holds the tier chain, timeouts and retry settings; model strings and API bases arrive as environment variables referenced with `os.environ/VAR`. Plugin-side values are environment variables with defaults in `Settings`. Values that need string assembly (the Cloudflare base URL) are built by `run_gateway.ps1` and passed as one variable.

```
# Secrets
OPENROUTER_API_KEY=
CF_AIG_TOKEN=
LITELLM_MASTER_KEY=
CF_API_TOKEN=               # setup scripts only
# Identifiers
CF_ACCOUNT_ID=
CF_GATEWAY_ID=
# Models, pinned in Milestone 1 (full LiteLLM strings)
T1_MODEL=openrouter/<model-a>:free
T2_MODEL=openrouter/<model-b>:free
T3_MODEL=ollama_chat/qwen2.5-coder:1.5b
# Plugin parameters (initial values, TRD §4-6)
CLIENT_RPM=30
UPSTREAM_RPM_CAP=15
UPSTREAM_DAILY_CAP=40
BUDGET_USD_DAILY=0.05
MAX_TOKENS_CEILING=256
BREAKER_S=60
# Derived by run_gateway.ps1 from -Mode, -RunId and optional -T1Base/-T2Base (never set by hand)
# GATEWAY_MODE = real or mock;  GATEWAY_DB = data/real.db or data/mock-<run_id>.db
# T1_API_BASE, T2_API_BASE
#   real: https://gateway.ai.cloudflare.com/v1/<account>/<gateway>/openrouter
#   mock: http://127.0.0.1:9100/t1 and /t2, or a refused / non-routable override
```

`.env.example` ships placeholder values only. `BUDGET_USD_DAILY` is hypothetical money (TRD C4).

## 9. Repository structure

```
llm-gateway/
├── README.md                  # quick start, diagrams, results (Phase 4)
├── .env.example  .gitignore  requirements.txt
├── docs/
│   ├── PRD.md  TRD.md  architecture.md  implementation-plan.md
│   └── runbook.md  incident-001.md  case-study.md  screenshots.md   # later phases
├── gateway/
│   ├── config.yaml
│   ├── gateway_hooks.py  gateway_core.py  schema.sql
├── mock_upstream/server.py
├── harness/
│   ├── client.py  scenarios.py  faults.py  load.py  prompts.jsonl
├── scripts/
│   ├── run_gateway.ps1  setup_ollama.ps1  cf_setup.py
│   ├── report.py  check_secrets.py
├── config/                    # reference_price.json, cloudflare_gateway.json
├── tests/                     # unit tests (gateway_core, report math, schema)
├── monitoring/                # M10: exporter.py, desktop_notifier.py, versions.json, prometheus/, alertmanager/, grafana/
│   └── runtime/               # git-ignored: Telegram files, Prometheus and Grafana data, logs, process ids
├── tools/                     # git-ignored: Prometheus, Alertmanager, Grafana binaries
├── data/                      # git-ignored: *.db
└── results/<run_id>/          # summary.json committed; raw exports git-ignored
```

`design-system.md` is skipped: there is no UI.

## 10. Test topology

```mermaid
flowchart LR
    H["Harness<br/>harness/*.py"] -->|"requests"| G["Gateway 127.0.0.1:4000"]
    H -->|"set faults per tier"| M
    G -->|"T1, T2 in mock mode"| M["Mock upstream :9100<br/>paths /t1 and /t2"]
    G -->|"T1, T2 in real mode"| CF["Cloudflare then OpenRouter"]
    G -->|"T3 in both modes"| O["Ollama :11434"]
    G --> D[("SQLite file for this run")]
    D --> RP["scripts/report.py"]
    RP --> R["results/run_id/summary.json"]
    H -->|"client-side timings"| R
```

- The mock exposes `/t1/v1/chat/completions` and `/t2/v1/chat/completions` plus `POST /__admin/fault {"tier","mode","p"}` with modes `ok | 500 | 503 | 401 | 429 | hang | flaky | malformed | empty` (`malformed` returns HTTP 200 with an unparsable body; `empty` returns HTTP 200 with empty message content; both added by plan amendment P4). The server binds `127.0.0.1` only, so admin calls are loopback only. It also exposes `GET /__admin/stats` (request counts per tier and action, used by X7) and takes `--seed` (one seeded generator per tier, NFR-6) and `--hang-s`. `p` applies to every mode (default 1.0; `flaky` is a 500 with default `p` 0.5).
- **Internet-off scenarios** (X5): in mock mode the harness restarts the gateway with `-T1Base` / `-T2Base` overrides that point at a refused port (`http://127.0.0.1:9`, X5a, the same fault as X4's closed-port variant, reported once) or a non-routable address (`http://10.255.255.1:9100`, X5b). No proxy variables are involved, so Ollama is unaffected. X5c (adapter disabled, real mode) is a one-time manual run.
- **Mode comes from the launcher only** (`run_gateway.ps1 -Mode real|mock -RunId <id>`). It selects the config file, the mode label and the SQLite path, so `.env` cannot point a mock run at `data/real.db`.
- **Scenario isolation:** the harness restarts the gateway for every scenario with that scenario's overrides (limits, caps, fault targets). A restart also clears the in-memory breakers. Each mock run starts from a fresh `data/mock-<run_id>.db`, so an earlier scenario's quota counter cannot trip the next one (for example L1's 200 calls versus X7's cap of 3). Real mode keeps `data/real.db`.

## 11. Deployment

Local only, no containers (Docker is not installed and not needed).

| Item | Value |
|---|---|
| Prerequisites | Windows 10 22H2, Python 3.14.3 (fallback: `uv` Python 3.12 **[TEST S8]**), Ollama for Windows (≥ 4 GB install plus the 986 MB model; 11.3 GB free on C:), Cloudflare Free account, OpenRouter account with no credits |
| Processes and ports | Ollama `127.0.0.1:11434` → mock upstream `127.0.0.1:9100` (mock mode only) → gateway `127.0.0.1:4000` (`scripts/run_gateway.ps1 -Mode real or mock, -RunId <id>`) → harness. Monitoring, started before the gateway (`scripts/run_monitoring.ps1 -Action start`): exporter `9108`, notifier `9109`, Prometheus `9090`, Alertmanager `9093` (cluster port off), Grafana `3000` (optional), all on `127.0.0.1` |
| Binding | `--host 127.0.0.1` explicitly; LiteLLM defaults to `0.0.0.0` **[V]** |
| Workers | 1 (in-memory limiter, breaker, counters) |
| Cloudflare resources | One gateway (the one named in `CF_GATEWAY_ID`): authentication on; cache on, TTL 3600 s; rate limit 15 per 60 s sliding; request logging on; payload collection off through the static upstream header `cf-aig-collect-log-payload: false` (a per-request header **[V]**, set in `extra_headers`, not a gateway setting); no provider keys stored; "Unified Billing for third-party providers" off (amendment P5); no policies, no credits, no Guardrails, no Logpush |
| Provisioning | Dashboard steps documented in Milestone 2; `scripts/cf_setup.py` only for API calls verified against the docs at that time |
| Backups | None. `results/*/summary.json` is committed; the DBs are reproducible |
| Teardown | Delete the Cloudflare gateway, revoke the Cloudflare and OpenRouter keys, delete `data/` |
| CI | None in MVP |

## 12. Decisions log

| # | Decision | Reason | Rejected alternatives |
|---|---|---|---|
| D1 | LiteLLM Proxy is the single endpoint | Part of the requested stack; OpenAI-compatible; documented hooks and fallbacks **[V]** | Own server from scratch (kept as fallback if S3 fails) |
| D2 | Cloudflare reached through the `/openrouter` pass-through | Compat endpoint is deprecated for single-model calls; OpenRouter is not documented as a provider for dynamic routes **[V]** | Dynamic routes, model aliases, Universal Endpoint |
| D3 | Fallback = LiteLLM `fallbacks` chain + plugin breaker | Observable per attempt, mockable, one component (TRD §13) | OpenRouter `models` array; Cloudflare routes |
| D4 | Plugin split into `gateway_core.py` (pure) and `gateway_hooks.py` (LiteLLM glue) | Unit tests run without LiteLLM; smaller blast radius | One file |
| D5 | SQLite: `data/real.db` plus a fresh file per mock run, WAL, one writer thread | Zero install; enough for tens to thousands of rows; keeps mock and real state apart | Postgres (LiteLLM budgets need it; Docker not installed), JSONL |
| D6 | No LiteLLM database, virtual keys or UI; master key only | Those features need Postgres **[V]**; we own budgets in the plugin | LiteLLM budgets |
| D7 | Single worker | In-memory state is per process **[INF]** | Multiple workers + Redis |
| D8 | Cloudflare owns the cache; LiteLLM cache off | So repeats reach Cloudflare and its HIT metric is real | LiteLLM local cache (kept only if S1 fails) |
| D9 | Helicone dropped | Ownership banner, maintenance-only OpenRouter integration, unknown free-tier overage (Phase 0) | Helicone proxy |
| D10 | Standard-library harness, mock, report | Only `litellm[proxy]` and `pytest` are third-party **[INF]**, plus `prometheus-client` for the M10 exporter (amendment M10); fewer install and supply-chain risks | `requests`, FastAPI, pandas |
| D11 | `ollama_chat/` model prefix | Docs recommend it for better responses **[V]** | `ollama/` |
| D12 | Prompt hash in logs, never prompt text; Cloudflare payload logging off | Free-model retention unknown; synthetic prompts anyway | Full prompt logging |
| D13 | Bind to `127.0.0.1` | LiteLLM defaults to `0.0.0.0` **[V]** | Default bind |
| D14 | Mode, config file and DB path come from the launcher only; derived `GATEWAY_DB` replaces the TRD name `GATEWAY_STATE_DB`; mock runs use a fresh DB each | A `.env` default can never point a mock run at the real DB; no counter leaks between scenarios | Mode set in `.env`; one shared mock DB |
| D15 | Non-streaming only in MVP | Cloudflare stream caching and LiteLLM stream failover unverified | Streaming now |
| D16 | Planning docs in `docs/` | The root stays tidy | Everything at root |
| D17 | Reference price frozen per run in `config/reference_price.json` | Hypothetical cost must be reproducible and labelled | Live price lookup per request |
| D18 | Monitoring reads the SQLite log read-only from its own process (M10) | Gateway behaviour and quota untouched | LiteLLM's Prometheus callback (changes the gateway) |
| D19 | Prometheus rules and Alertmanager, native Windows builds, pinned and SHA-256 checked | Rules testable with `promtool`; no Docker, little RAM | Grafana alerting; a Python watcher |
| D20 | Multiwindow burn-rate alerts on three SLOs, in a real and a separate demo time scale | A demo alert within minutes never looks like a real one | One set of windows |
| D21 | Telegram token and chat id read by Alertmanager from git-ignored files the launcher writes from `.env` | No secret in a committed config or on a command line | Values in `alertmanager.yml` |
| D22 | Pop-up text passed to PowerShell only in environment variables | Alert text can never run as a command | Text inside the command |
| D23 | `GatewayDown` only after the gateway was seen up | Starting the monitoring first does not page | Alert on any failed probe |

## 13. Open items carried into Milestone 1

- Preview all Mermaid diagrams on GitHub or VS Code and fix any syntax error.
- Confirm the sibling import (`gateway_core`) from the callback file, and that LiteLLM accepts the config files by name (S3, S8).
- Check the order of per-attempt log events versus the post-call hook (S3, §6).
- Requests rejected by LiteLLM's master-key check are not logged (§3, step 2).
- Pin the T1/T2 model IDs and LiteLLM version from live data; check free disk before installing Ollama.

## 14. TRD amendments (approved 2026-12-07, applied to TRD.md)

This document changed four details of the TRD. They are applied in TRD.md §6, §10 and §11.

| # | TRD text affected | Change | Why |
|---|---|---|---|
| A1 | §6 and §10: env var `GATEWAY_STATE_DB`, "separate state files" | Derived `GATEWAY_DB`, set by the launcher from `-Mode` and `-RunId`; mock runs get a fresh DB per run | One source of truth for mode; no counter leakage (D14) |
| A2 | §10 X5a/X5b (proxy variables) | Use `api_base` overrides: a refused port, or a non-routable address (§10 here). X5a and X4's closed-port variant are the same fault | Mock T1/T2 are plain HTTP to loopback, which proxy variables do not affect |
| A3 | §10 test configuration | The harness restarts the gateway for every scenario with that scenario's overrides, from a fresh mock DB | Breakers and counters would otherwise leak between scenarios |
| A4 | §11 S3 | Add a check of per-attempt log-event order versus the post-call hook, and of finalization when events arrive late | Order is undocumented; row completeness depends on it |

Plan amendments P1–P4 (approved 2026-12-07 with `implementation-plan.md`) are recorded in TRD §13 item 6. The one that changes this document is P4: the mock fault modes `malformed` and `empty` (§10). Amendment P5 (approved and applied 2026-12-07, TRD §13 item 7) also changes it: the `byok_only` wording in §8 and §11 is replaced by "no provider keys stored, Unified Billing for third-party providers off".

Amendment M3 (approved and applied 2026-12-07, after Milestone 3) aligns §6, §7 and §10 with the Milestone 3 code and replaces wording about the project's purpose; see TRD §13 item 8 and `amendment-m3.md`.

Amendment M10 (approved and applied 2026-12-14, Milestone 10) adds the monitoring to §1, §2, §9, §11 and §12 and widens D10 for `prometheus-client`; see TRD §13 item 9 and `amendment-m10.md`.
