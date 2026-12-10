# Settings reference

Every exact setting of the gateway in one place. Each row names where it is set and where it comes from: a TRD or architecture section, a spike result, or a code default. Tags as everywhere: **[V]** read in official docs, **[INF]** inferred, **[TEST S#]** unproven until live spike S# passes. Nothing here is promoted past its evidence. If a row disagrees with the code or with an approved spec, the spec wins and this file is wrong: fix it.

Status (2026-12-07, Milestone 4b): the plugin parameters (section 4), the mock upstream (section 6), `gateway/config.yaml`, `gateway/gateway_hooks.py` and `scripts/run_gateway.ps1` exist and were run against the mock; sections 3 and 5 give their actual values. Milestone 4b then ran the real path: S1b, the real subset of S3 and S10b passed, and S5 is answered except its reset boundary (one read after 00:05 UTC is still to be made). Rows below say which spike settled them; amendments A9 to A11 in [spikes.md](spikes.md) would change section 4.

## 1. Cloudflare AI Gateway (dashboard; mirrored in `config/cloudflare_gateway.json`)

| Setting | Value | Evidence |
|---|---|---|
| Gateway id | the value of `CF_GATEWAY_ID` in `.env` (id equals name) | Dashboard Settings 2026-12-07 |
| Authentication | on | **[V]**; S1a: a request with `cf-aig-authorization` returned 200 |
| Cache responses | on | **[V]**; S2 (MISS then HIT) in [spikes.md](spikes.md) |
| Cache TTL | 3600 s (allowed 60 s to one month) | **[V]** (TRD §5) |
| Rate limit | 15 requests per 60 s, sliding (`rate_limiting_limit`, `rate_limiting_interval`, `rate_limiting_technique`) | **[V]** field names; sliding accepted **[INF]**; S10a and S10b saw the Cloudflare 429 (error 2003); the window is approximate, not a strict last-60-s count (F17) |
| Request logging | on | Dashboard; log regime unclear, see [setup-cloudflare.md](setup-cloudflare.md) |
| Retry requests | off | Dashboard |
| Provider keys (BYOK) | none stored | Amendment P5 (the key travels in `Authorization`) |
| Unified Billing credits | none loaded | Amendment P5 |
| Unified Billing for third-party providers | off | Amendment P5; this toggle did not block a keyless request (F6) |
| Guardrails, DLP, Logpush, Policies | off | Amendment P5 (Policies are FR-17, Later) |

These are not changed without approval. Cloudflare Free allows no spend, and actual spend must stay $0.00.

## 2. Headers on the upstream call (T1 and T2 only)

| Header | Value | Set by | Evidence |
|---|---|---|---|
| `Authorization` | `Bearer <OPENROUTER_API_KEY>` | LiteLLM, standard | **[V]** (TRD §4.1) |
| `cf-aig-authorization` | `Bearer <CF_AIG_TOKEN>` | `litellm_params.extra_headers`; value read from the environment (`CF_AIG_AUTH_HEADER`, composed by the launcher) | **[V]** header; env expansion inside the map works, seen arriving at the mock (M4a); accepted by Cloudflare through LiteLLM (S1b, n = 5) |
| `cf-aig-max-attempts` | `1` | static `extra_headers` | **[V]** header; arrives on the upstream request (M4a, mock); S5: no hidden retry seen, one Cloudflare log entry per failed attempt (n = 9), but the gateway's own Retry setting is off, so the header's effect alone is not isolated **[INF]** |
| `cf-aig-collect-log-payload` | `false` | static `extra_headers` | **[V]** per-request header (architecture §11); keeps prompt and reply bodies out of Cloudflare logs. Arrives on the upstream request (M4a, mock). Effect seen in the dashboard (M6, 2026-12-07, n = 1 each): the `m5-real-001` entry shows Request and Response as "Not available", a direct call without the header shows both bodies. The header is the likely cause **[INF]**; not isolated (the two calls differ in client too) |
| `cf-aig-skip-cache` | `true` on chaos and failure tests | hook, from the client's `x-gateway-skip-cache`, merged into the deployment's headers in `async_pre_call_deployment_hook` | **[V]** header; mechanism passed S3 in mock (M4a); S3 real (M4b): the request was not served from the cache (n = 1) |
| `cf-aig-metadata` | `{"run_id": ..., "scenario": ..., "request_id": ...}` (at most 10 entries, 12 KB; keys with no value are left out) | hook, same merge | **[V]** limits; mechanism passed S3 in mock (M4a); S3 real: shown in the Cloudflare log entries with the right values; dashboard filter works (M6, 2026-12-07): key `request.metadata.run_id`, equals; counts for `m5-real-001` 2, `m4b-S3` 6, `m4b-S10b` 4 matched the report's expected Cloudflare entries |

## 3. LiteLLM proxy (actual values; `gateway/config.yaml`, Milestone 4a)

| Setting | Value | Evidence |
|---|---|---|
| Config file | `gateway/config.yaml`, the same file in both modes: everything that differs arrives through environment variables the launcher sets (amendment A3, approved) | M4a |
| Listen address | `--host 127.0.0.1 --port 4000` (the launcher's `-Port` changes the port only). Never anything but loopback | TRD FR-1 (LiteLLM binds `0.0.0.0` by default **[V]**), architecture D13. Mock mode: a connection to the machine's LAN address was refused (integration test) |
| Workers | 1 (`--num_workers 1`, the default): limiter, breaker and counters live in memory | **[V]** default; reason **[INF]** (TRD §4.3) |
| Master key | `general_settings.master_key: os.environ/LITELLM_MASTER_KEY`. A request with no key or a wrong key gets 401 | Integration test (mock, M4a) |
| Callback | `litellm_settings.callbacks: gateway_hooks.handler`, the instance, not the class. LiteLLM loads the file from beside the config by path | S3 PASS in mock |
| Retries | `num_retries: 0`. One attempt per deployment per request | S4: with T1 returning 500, the mock saw exactly one T1 and one T2 request (n = 1) |
| Cooldowns | `disable_cooldowns: true` (our breakers replace LiteLLM's 5 s cooldown) | S4: three consecutive requests with T1 answering 503 made three T1 attempts, so no cooldown skipped T1 (mock, n = 3) |
| Timeouts | `timeout: os.environ/T1_TIMEOUT_S`, `T2_TIMEOUT_S`, `T3_TIMEOUT_S`. Defaults 20, 20, 60 s in `.env.example` (an environment value is a string, and LiteLLM accepted it: with `T1_TIMEOUT_S=2` a hung T1 failed over after about 2 s, mock) | **[V]** parameter; values initial, tuned after S9 (TRD §4.3, §13) |
| Tier names | T1 `gateway-default`, T2 `gateway-t2`, T3 `gateway-t3` | TRD §4.1 (FR-2) |
| Chain | `gateway-default` falls back to `gateway-t2`, then `gateway-t3`. T3 is also reached directly: the hook rewrites `model` to `gateway-t3`, and that name has no fallback | S3 and S4 PASS in mock; the full table of faults is in [spikes.md](spikes.md) |
| T1, T2, T3 models | `T1_MODEL`, `T2_MODEL`, `T3_MODEL` from `.env.example` or `.env` (pinned 2026-12-07). The hook maps a deployment to a tier by this string, so the three must differ | `.env.example`; `gateway_hooks.py` refuses to start otherwise |
| T1, T2 base URLs | `T1_API_BASE`, `T2_API_BASE`, set by the launcher. **LiteLLM appends `/chat/completions`**, so each base ends in `/v1` (section 5) | M4a: mock saw `/t1/v1/chat/completions`; S1b: the real base ending in `/v1` works against Cloudflare |
| T3 base URL | `T3_API_BASE`, default `http://localhost:11434` (Ollama), model prefix `ollama_chat/`. A test sets both in the calling shell to a mock | **[V]** (TRD §4.1). S10b: one real run through the gateway, 14.3 s with the model not loaded, content returned (n = 1) |
| T2 reasoning | request body `reasoning: {"enabled": false}`, forwarded with `litellm_params.extra_body` | M4a: arrived at the mock on T2 only (n = 1). Effect at OpenRouter: F3 (n = 1 straight to Cloudflare); through LiteLLM S1b returned content in 5 of 5 (reasoning tokens 0 in the 2 responses read in full). T1 may need the same (T1 never answered 200, so untested) |
| LiteLLM's own cache | off (not configured), so repeats reach Cloudflare and its HIT count means something | TRD §5 |
| `GET /health` | `model_info.disable_background_health_check: true` on T1 and T2, with `general_settings.health_check_skip_disabled_background_models: true`: `/health` calls T3 only. Without them it called T1 and T2 once each, and those calls skipped the hooks, so no row and no quota count (mock, by hand, 2026-12-10, n = 1) | **[V]** the `/health` endpoint's own docstring in litellm 1.112.2; integration test `test_health_never_calls_the_cloud_models` (mock) |
| Streaming | not supported; rejected with 400 | FR-10; integration test |
| T3 cold flag | the `t3_cold` column stays NULL in M4a. The rule (a T3 attempt over 3x the warm median) needs S9's warm numbers and is not implemented yet | Design choice, tuned after S9 (TRD §4.5) |
| `OLLAMA_KEEP_ALIVE` | Ollama default is 5 min **[V]**; raise it for test runs. The value is chosen in Milestone 5 and is not set yet | TRD §4.5 |

Per-attempt signals come from `async_pre_call_deployment_hook`, `async_post_call_success_deployment_hook` and `async_post_call_failure_deployment_hook`, not from `async_log_failure_event`, which fires once per request (S3, [spikes.md](spikes.md) F9). The row is finalized in `async_post_call_success_hook` or `async_post_call_failure_hook`; those run after the deployment hooks and before the response-headers hook (S3, mock). `GatewayHooks._settle` still waits up to 2 s for an attempt that has started and not reported, and writes it as outcome `unknown` if it never does.

## 4. Plugin parameters (`Settings` in `gateway/gateway_core.py`)

Read from the environment by `Settings.from_env`. A blank or missing variable means the default. A negative or non-numeric value makes `Settings.from_env` raise `ValueError` (`MAX_TOKENS_CEILING` must also be at least 1); the gateway then refuses to start and names the variable, rather than running with a guard it did not configure.

| Variable | Default | Unit | Control | Meaning | Source |
|---|---|---|---|---|---|
| `CLIENT_RPM` | 30 | requests per 60 s per client id | C1 | Over it: 429 with `Retry-After` | TRD §6 |
| `UPSTREAM_RPM_CAP` | 15 | upstream calls per 60 s | C3 | Over it: route to T3 (`quota_rpm`). Sits below OpenRouter's 20/min **[V]** | TRD §6 |
| `UPSTREAM_DAILY_CAP` | 40 | upstream calls per UTC day | C3 | Over it: route to T3 (`quota_cap`). OpenRouter allows 50/day **[V]** | TRD §6, NFR-2 |
| `BUDGET_USD_DAILY` | 0.05 | hypothetical USD per UTC day | C4 | At or over it: route to T3 (`budget`). Checked before a request, so it can overshoot by one | TRD §6 |
| `MAX_TOKENS_CEILING` | 256 | tokens | C5 | Default and cap for `max_tokens` and `max_completion_tokens`. Clamped, never rejected | TRD §6, FR-10 |
| `BREAKER_S` | 60 | seconds | FR-4 | Time a breaker stays open before one probe | TRD §4.4 |

Constants that are not environment variables: `window_s` 60 (the "60 s" of C1 and C3), `aliases` `("gateway-default",)` (the only model name a client may send), `t3_alias` `gateway-t3`, `key_url` `https://openrouter.ai/api/v1/key` (read in real mode only; mock mode never leaves the machine), `reconcile_every` 10 (counted calls between reads of that URL; A10).

Counting rule of C3 (TRD §6, amendment A10, applied 2026-12-07): +1 per T1 or T2 attempt that returned HTTP 200 and was not a Cloudflare cache HIT. An error response, a timeout, a refused connection and a request Cloudflare refused count 0. Basis: S5 measured OpenRouter's displayed counter (`GET /api/v1/key`, `free_model_daily_requests.used`), which moved only on HTTP 200 non-HIT completions ([spikes.md](spikes.md) F16). The guard reads that counter at startup and after every 10 counted calls and keeps the larger of its own count and OpenRouter's; if the read fails, its own count stands. **Risk:** whether OpenRouter's enforcement at 50 uses the displayed number (its documentation says failed attempts count **[V]**) is not shown; if it counts failures, the local count runs behind, and the reconcile and the cap of 40 are the margin.

Failure classes (TRD §4.2, amendment A9, applied 2026-12-07): a 429 whose text says "rate-limited upstream" (`PROVIDER_THROTTLE`; OpenRouter's wording when the model's provider is throttled) is model-level and opens no breaker; every other 429, and 401/402/403, is account-level. The marker was seen in a direct 429 body (S1a, F4). Through the proxy it worked once (M5, run id `m5-real-001`, n = 1): after a real T1 429 the `account` breaker stayed closed, inferred from the row's `breaker_state` because attempt rows do not store the failure class.

Routing order in `decide_route`: quota, then budget, then the `path` breaker, then the `account` breaker. Any error inside a guard routes to T3 (`guard_error`), never to an unguarded upstream call (NFR-5).

### Budget arithmetic **[INF]** (not measured)

Reference price (`config/reference_price.json`): `google/gemma-4-26b-a4b-it`, $0.00000009 per prompt token and $0.00000027 per completion token, read 2026-12-07 from OpenRouter's public models list. One call with 100 prompt tokens and 256 completion tokens costs about $0.000078. The 40-call daily cap therefore reaches about $0.003, and even at 2,000 prompt tokens per call about $0.01. **At the defaults C4 does not trip before C3 does.** Tests and scenario X8 must lower `BUDGET_USD_DAILY` to below the cost of two requests (the mock counts prompt characters ÷ 4 + 1 and one completion token, so an 11-character prompt costs about $0.0000005 per call and `0.000001` trips after two calls). Report C4 in the case study as a designed control that is exercised in mock mode, not as something real traffic reaches.

## 5. Values the launcher derives (never set by hand)

| Variable | Real mode | Mock mode |
|---|---|---|
| `GATEWAY_MODE` | `real` | `mock` |
| `GATEWAY_DB` | `data/real.db` (holds the daily quota counter; never delete) | `data/mock-<run_id>.db`, fresh each run |
| `T1_API_BASE`, `T2_API_BASE` | `https://gateway.ai.cloudflare.com/v1/<account>/<gateway>/openrouter/v1` | `http://127.0.0.1:9100/t1/v1` and `/t2/v1`, or a refused or non-routable override with `-T1Base` and `-T2Base` (X4, X5) |
| `GATEWAY_RUN_ID` | empty | the `-RunId`; the default `run_id` of a row when the client sends no `x-run-id` |
| `LITELLM_MASTER_KEY` | from `.env` | `sk-mock-<RunId>` (a throwaway; the launcher prints it, mock mode only) |
| `OPENROUTER_API_KEY`, `CF_AIG_TOKEN` | from `.env` | throwaways (`sk-or-mock`, `mock-cf-token`), so mock mode never touches a real secret |
| `CF_AIG_AUTH_HEADER` | `Bearer <CF_AIG_TOKEN>`, composed by the launcher | same, with the throwaway |
| `-InvalidProviderKey` (switch) | replaces the OpenRouter key the gateway sends with a made-up value, in the launcher's process only (scenario X1r); `.env` is not edited | refused: the mock answers 401 on request |
| `PYTHONUTF8` | `1` | `1`; without it a redirected cp1252 stdout crashes the proxy's startup banner ([spikes.md](spikes.md) F7) |

Path form (resolved in M4a for the mock): LiteLLM appends `/chat/completions` to `api_base`, so a base must end in `/v1`. The request that worked in S1a was `<gateway>/openrouter/v1/chat/completions`, so the real base above is the S1a path minus the suffix. S1b confirmed that the real call works through LiteLLM.

Source: architecture §8 and D14. The launcher reads `.env.example` first (the non-secret defaults) and, in real mode, overlays the non-empty values of `.env` on top; it never prints either. Any variable that is not in the derived list above may be set in the calling shell first and then wins over both files: the six guard parameters of section 4 (mock runs for X7, X8 and L1 use this), the three timeouts, and the model and T3 base settings (the integration tests point T3 at a mock this way). In PowerShell: `$env:UPSTREAM_DAILY_CAP = '3'; .\scripts\run_gateway.ps1 -Mode mock -RunId x7-002`.

## 6. Mock upstream (`mock_upstream/server.py`)

Standard library only, binds `127.0.0.1` and nothing else, so the admin endpoints are loopback only.

| Setting | Value |
|---|---|
| Port | `--port`, default 9100 |
| Seed | `--seed`, default 0. One generator per tier, so a given seed gives the same fault sequence (NFR-6) |
| Hang length | `--hang-s`, default 120 s. A `hang` request sends nothing and is released only by the client's own timeout |
| Chat paths | `POST /t1/v1/chat/completions`, `POST /t2/v1/chat/completions`. Answers in OpenRouter shape with `usage` token counts |
| Set a fault | `POST /__admin/fault` with `{"tier": "t1"\|"t2", "mode": ..., "p": 0..1}` |
| Count requests | `GET /__admin/stats` returns `{"t1": {"total": n, "<action>": n}, "t2": ...}`. X7 uses it to show zero further upstream calls |
| See what arrived | `GET /__admin/captured`: per request the path, the header names, the `cf-aig-*` values except `cf-aig-authorization`, and the body without its messages. It never holds an `Authorization` value or prompt text |
| Reset | `POST /__admin/reset`: every tier ok, counts zero, nothing captured, generators reseeded |

| Mode | Response | Meaning to the gateway |
|---|---|---|
| `ok` | 200, content `ok` | Success |
| `500`, `503` | that status, JSON error body | Model-level |
| `401` | 401 | Account-level |
| `429` | 429 with `X-RateLimit-Limit/Remaining/Reset` | Account-level |
| `hang` | no response | Model-level timeout. If T1 and T2 both hang in one request, the `path` breaker opens (TRD §4.2) |
| `flaky` | 500 with probability `p` (default 0.5), else ok | Used by L3 (30% means `p` = 0.3) |
| `malformed` | 200 with a truncated, unparsable body | Model-level; LiteLLM behavior **[TEST S4]** |
| `empty` | 200 with `content: ""` | Success to LiteLLM, failure in the SLO (TRD §4.2) |

`p` applies to every mode (default 1.0, and 0.5 for `flaky`); a request where the fault does not fire is answered as `ok`.

## 7. Open items that change this file

| Item | Decided by | Changes |
|---|---|---|
| Does the free-model counter reset at 00:00 UTC | Partly answered: read 0 at 03:58 UTC on 2026-12-08 after 20 the day before, so not a rolling window; the exact time is not pinned (a read between 00:00 and 00:05 UTC would). 0 calls | section 4, the guard's day rollover (the UTC-day key is consistent with the reading) |
| Do T1 and T2 share the 50/day; does OpenRouter's enforcement at 50 use the displayed counter; does a timed-out call count | not shown: needs a T1 200, reaching the limit, and a real timeout | section 4 counting rule (a call with no HTTP response counts 0 today, which may undercount a hung call OpenRouter did receive) |
| Does the A9 marker keep working (seen once, n = 1); a stored per-attempt failure class would show it directly | Phase 3 real runs; optional schema change (needs approval) | section 4 failure classes |
| `X-RateLimit-Reset` through LiteLLM; isolating `cf-aig-collect-log-payload` (same client, with and without the header); the `m4b-S1b` metadata filter | Phase 3 or a later spike | section 2 tags |
| Timeouts and `t3_cold` threshold | S9 numbers, Phase 3 | section 3 timeouts |
