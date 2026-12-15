# TRD: Multi-Provider LLM Gateway with Fallback Routing and Cost Controls

Status: APPROVED 2026-12-07, with both PRD amendments in §13 and architecture amendments A1–A4 (applied in §6, §10, §11; see architecture.md §14) and implementation-plan amendments P1–P4 (applied in §4.2, §10, §11; see §13 item 6) and P5 (applied in NFR-1; see §13 item 7) · Implements: [PRD.md](PRD.md)
Diagrams, schema DDL and repo layout live in `architecture.md` (next document). This file defines *what the system must do and how it is measured*.

**Evidence tags.** **[V]** read in official docs on 2026-12-07. **[INF]** inferred from docs, not stated. **[TEST S#]** must be proven by live spike S# (§11) before it is relied on. Every numeric parameter in this file is an *initial value* to be tuned from measurement.

## 1. System in one paragraph

A client sends an OpenAI-style `POST /v1/chat/completions` to the **gateway endpoint**: a LiteLLM Proxy on `127.0.0.1:4000` with a small policy plugin (a "hook" file: Python code LiteLLM calls before and after each request). Tiers **T1** and **T2** are two free OpenRouter models reached *through Cloudflare AI Gateway* (cache, upstream rate limit, analytics). **T3** is a local Ollama model, reached directly. The policy plugin enforces the client rate limit, the quota and budget guards and a circuit breaker, and writes one SQLite row per request.

## 2. Functional requirements

| ID | Requirement | PRD | MVP |
|---|---|---|---|
| FR-1 | Serve `POST /v1/chat/completions` (non-streaming) at `http://127.0.0.1:4000` with model `gateway-default`; require `Authorization: Bearer <LITELLM_MASTER_KEY>`. LiteLLM's default bind is `0.0.0.0` **[V]**, so start with `--host 127.0.0.1`. | US1 | Yes |
| FR-2 | Tier chain: `gateway-default` (T1) → `gateway-t2` (T2) → `gateway-t3` (T3), via LiteLLM `fallbacks`. Model IDs come from config/env, never code. | US2, US3 | Yes |
| FR-3 | Failure handling follows the classification in §4.2. | US2, US3 | Yes |
| FR-4 | Circuit breaker (stop sending traffic to a path that keeps failing, then probe it again) per §4.4. | US2, US6 | Yes |
| FR-5 | Cache per §5. | US4 | Yes |
| FR-6 | Client-facing rate limit: reject with **429** (§6, C1). | US5 | Yes |
| FR-7 | Upstream-protection limit at Cloudflare; an upstream 429 degrades to T3, never reaches the client (§6, C2). | US5 | Yes |
| FR-8 | Daily upstream-call quota guard; at cap, route to T3 (§6, C3). | US6 | Yes |
| FR-9 | Dollar-equivalent budget guard (hypothetical price); over budget, route to T3 (§6, C4). | US6 | Yes |
| FR-10 | Request validation before any upstream call: non-empty `messages` whose items each have a string `role`; a known client-callable model alias (`gateway-default`; `gateway-t2` and `gateway-t3` are internal tiers); no `stream: true`; `max_tokens` and `max_completion_tokens` defaulted and capped at a ceiling (initial 256), and a positive integer when given. Invalid requests get a 400 and never consume quota. | US6 | Yes |
| FR-11 | One SQLite row per request that reaches the endpoint (§7), including rejected and failed requests. Logging failure must never fail the request. | US7 | Yes |
| FR-12 | Annotate every response with `x-gateway-request-id`, `x-gateway-tier`, `x-gateway-failover-reason` (via `async_post_call_response_headers_hook` **[V]** signature; behavior **[TEST S3]**). | US1, US7 | Yes |
| FR-13 | `report` script reads the log and prints the SLO table in §8 for a run id. | US7, US10 | Yes |
| FR-14 | Harness: failure scenarios and load tests in §10, each writing `results/<run_id>/`. | US8 | Yes |
| FR-15 | Secrets only from environment (§9). | US9 | Yes |
| FR-16 | Streaming through all tiers. | US12 | Later |
| FR-17 | Cloudflare Policy hard cap with `cf-aig-custom-cost`. | US11 | Later |

## 3. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-1 Cost | Actual spend $0.00. No credits, no card, no Unified Billing, Guardrails, Logpush or paid models. No provider keys stored in the Cloudflare gateway and "Unified Billing for third-party providers" off **[V]** (dashboard, 2026-12-07). The `byok_only` field is not settable in the dashboard and its enforcement was not shown (S1a, F6; amendment P5). |
| NFR-2 Quota safety | Upstream OpenRouter calls ≤ cap (initial 40) per UTC day against OpenRouter's 50. Failed attempts count **[V]**. Hidden retries (Cloudflare or LiteLLM) are off: `num_retries: 0`; Cloudflare `cf-aig-max-attempts: 1` **[TEST S5]**. |
| NFR-3 Overhead | Gateway-added latency (own code + LiteLLM + loopback) is measured with an instant mock upstream (L1) and reported, no target. |
| NFR-4 Resources | Must run beside Ollama in 7.9 GB RAM. Report peak RAM during runs; abort a run if available RAM < 512 MB (amended from 1 GB, [amendment-m7.md](amendment-m7.md) C9). |
| NFR-5 Reliability | An error in the quota or budget guard **degrades to T3** (it must never fall through to unguarded upstream calls, NFR-2). Errors in other plugin work (metadata injection, response annotation) fail open and are counted (`policy_errors`). The log write is best-effort and counted (`log_errors`). Restart restores quota counters from SQLite. |
| NFR-6 Determinism | Same config + same prompts file + same run id → same scenario sequence. Fault injection is scripted, not manual (except the one real "internet off" run). |
| NFR-7 Portability | Windows 10, PowerShell, Python (3.14.3 installed; fallback 3.12 via `uv` **[TEST S8]**). Third-party Python deps limited to `litellm[proxy]` and `pytest` **[INF]**, plus `prometheus-client` for the monitoring's exporter only (amendment M10); harness, mock upstream and report use the standard library. |
| NFR-8 Observability | Every §8 metric derivable from the SQLite log alone, so Cloudflare's 7-day retention never limits the evidence. |
| NFR-9 Security | See §9. |

## 4. Routing and fallback

### 4.1 Tiers

| Tier | LiteLLM name | Target | Notes |
|---|---|---|---|
| T1 | `gateway-default` | OpenRouter free model A via `https://gateway.ai.cloudflare.com/v1/{account}/{gateway}/openrouter` | Path form **[TEST S1]**: the Cloudflare docs show both `/openrouter/chat/completions` and `/openrouter/v1/chat/completions`. |
| T2 | `gateway-t2` | OpenRouter free model B, same path | Same OpenRouter key, so same account-level quota **[INF]**; **[TEST S5]**. |
| T3 | `gateway-t3` | `ollama_chat/qwen2.5-coder:1.5b` at `T3_API_BASE` (default `http://localhost:11434`; amendment A4) | Not behind Cloudflare. No cache. Use the `ollama_chat/` prefix **[V]**. |

Candidate A/B IDs, from the live OpenRouter list on 2026-12-07: `google/gemma-4-26b-a4b-it:free`, `nvidia/nemotron-3.5-lightning:free`. Re-checked and pinned in Milestone 1. Model quality is not assessed; we only need reachable models that return text chat completions.

Upstream headers sent by LiteLLM: `Authorization: Bearer <OPENROUTER_API_KEY>` (standard) and `cf-aig-authorization: Bearer <CF_AIG_TOKEN>` (authenticated gateway **[V]**). A static extra header is set with `litellm_params.extra_headers` **[V]**; reading its value from `os.environ/...` inside that map is **[INF]**, **[TEST S1]**.

### 4.2 Failure classification and action

LiteLLM's `fallbacks` cover "all remaining errors" (429, 500, etc.) **[V]**; connection errors and timeouts are not named **[TEST S4]**. LiteLLM cannot branch the chain by error subtype, so the classes below differ in *breaker behavior*, not in the chain.

| Class | Examples | This request | Breaker (§4.4) |
|---|---|---|---|
| Model-level | 5xx or model-error body from T1; a 429 that says the model's provider is "temporarily rate-limited upstream" (A9; body `Provider returned error`, seen straight from OpenRouter in S1a, F4; through LiteLLM it worked once, M5 n = 1); no response within T1 timeout | T1 → T2; if T2 fails too → T3 | None if only T1 failed. **If both T1 and T2 fail in one request, open the `path` breaker** (this also stops every hung request paying both timeouts). |
| Path-level | Connection refused, DNS failure, connect timeout to Cloudflare (internet off) | T1 fails, T2 fails the same way, then T3 | Open `path` breaker |
| Account-level | 401/402/403 (bad key, negative balance, gateway auth); a 429 that means our own limit: the OpenRouter free-model daily or per-minute limit, or a Cloudflare gateway limit (error 2003). A provider-side 429 is model-level (A9) | T1 fails, T2 attempted once and fails, then T3 | Open `account` breaker |
| Malformed response | HTTP 200 whose body cannot be parsed, or whose `choices[0].message.content` is empty | Unparsable body: LiteLLM raises, expected to fall back like a model-level failure **[TEST S4]**. Empty content: LiteLLM returns it as a success **[INF]**; no fallback, and the SLO counts it as a failure (§8) | As model-level |
| Caller error | 400-class from a malformed client request | Rejected by FR-10 *before* any upstream call | None |
| Local failure | T3 (Ollama) down or times out after upstream tiers failed | Clean JSON error `{"error": {"type": "gateway_unavailable", ...}}` with HTTP 502 or 504 (exact codes in architecture.md) | None |

**Deviation from PRD US2 (proposed amendment, §13):** the PRD says account-level failures "skip T2". LiteLLM cannot do that per request, so the first failure pays one extra fast-fail T2 attempt (≤ 1 extra quota unit, one extra error latency). The breaker prevents repeats.

### 4.3 Mechanics (LiteLLM Proxy + policy plugin)

- Registration: `litellm_settings.callbacks: gateway_hooks.handler` in `config.yaml`; the file sits beside `config.yaml` and the value is the *instance*, not the class **[V]**.
- `async_pre_call_hook(user_api_key_dict, cache, data, call_type)` **[V]**: validate (FR-10), client rate limit (C1), breaker/quota/budget checks (C3, C4); may raise `HTTPException` to reject (403 shown in docs, 429 **[INF]**, **[TEST S3]**) or rewrite `data["model"]` to `gateway-t3` (**[TEST S3]**: the docs show a rewrite but not that it re-routes the group).
- Per-attempt logging: built on `async_pre_call_deployment_hook`, `async_post_call_success_deployment_hook` and `async_post_call_failure_deployment_hook` **[V]** (amendment A2, spike S3 [mock]). `async_log_success_event` / `async_log_failure_event` are not used: the failure event fires once per request (F9). Fields from `standard_logging_object` **[V]**, if ever needed from `standard_logging_object` **[V]**: `response_time`, `prompt_tokens`, `completion_tokens`, `model_group`, `model_id`, `api_base`, `error_information`, `metadata`, `startTime`, `endTime`. Note `cache_hit` there means LiteLLM's own cache, not Cloudflare's.
- LiteLLM response headers available to clients **[V]**: `x-litellm-call-id`, `x-litellm-model-id`, `x-litellm-model-group`, `x-litellm-attempted-fallbacks`, `x-litellm-response-duration-ms`, `x-litellm-overhead-duration-ms`.
- Router settings: `num_retries: 0`; `disable_cooldowns: true` (our breaker replaces LiteLLM's 5 s cooldown, and single-deployment cooldown behavior is undocumented **[V]**, **[TEST S4]**); `timeout` per deployment **[V]**: `T1_TIMEOUT_S`, `T2_TIMEOUT_S`, `T3_TIMEOUT_S` in `.env`, defaults 20 s, 20 s, 60 s (initial; tuned after S9; amendment A4 makes them variables so tests can shorten them without editing the config).
- One worker (`--num_workers 1`, the default **[V]**), because the rate limiter, breaker and counters live in memory **[INF]**.
- **If hooks cannot do this (S3 fails):** replace the proxy front with a ~150-line standard-library or FastAPI wrapper that calls the LiteLLM Router SDK. Same behavior, we own the request path. Decision recorded in architecture.md.

### 4.4 Circuit breaker

Circuit breaker: after a failure it "opens" and sends traffic straight to T3 for a while; then one probe request tries T1 again.

- Opens when: a path-level or account-level failure (§4.2), or both T1 and T2 fail in one request.
- States per breaker (`path`, `account`): `closed` → `open` → `half-open` (after `BREAKER_S`, initial 60 s; a 429 carries `X-RateLimit-Reset` **[V]**, but reading it in the hook is **[TEST S3, S4]**, so the default is `BREAKER_S`) → `closed` on probe success, `open` again on probe failure.
- While open, the hook rewrites the model to `gateway-t3`: no upstream call, no quota use.
- Daily-cap 429: breaker stays open until a re-check of `GET /api/v1/key` shows remaining > 0 (`free_model_daily_requests` **[V]**; the call consumes no quota: 11 readings in spikes S1b, S3 and S10b, run ids `m4b-*`) or the UTC day rolls over **[ASSUMPTION]** (reset time is not documented).
- State is in memory; a restart closes breakers (acceptable; documented).

### 4.5 Failover time

`failover_ms = total_ms − serving_attempt_ms`, where `total_ms` = post-call hook time − pre-call hook time, and `serving_attempt_ms` = `endTime − startTime` of the successful attempt. It includes failed attempts, retries (zero by default) and tier switching, as the PRD defines. Cold-start of Ollama (model load) is reported separately from warm failover: `t3_cold` flag when the T3 attempt exceeds 3× the warm median (a design choice, tuned after S9; until S9 sets the threshold the column stays NULL, amendment A7); set `OLLAMA_KEEP_ALIVE` higher for test runs, default 5 min **[V]**.

## 5. Caching rules

Cloudflare cache **[V]** unless tagged.

- Enabled at gateway level; TTL **3600 s** (allowed 60 s – 1 month). Off by default, so we turn it on.
- Exact match only. The key is SHA-256 over provider, endpoint, model, the `Authorization` header and the full body, so changing `max_tokens` or `temperature` is a miss. Text and image responses only. Streaming caching is not documented (non-goal).
- Volatile: simultaneous identical requests can both miss. The harness sends repeats *sequentially*.
- Cache is checked before the provider call: a HIT uses no OpenRouter quota and costs 0.
- T3 responses are not cached (Ollama is not behind Cloudflare). LiteLLM's own cache stays **off**, otherwise repeats never reach Cloudflare and its HIT metric reads zero. (It becomes the fallback cache only if S1 fails.)
- Bypass: `cf-aig-skip-cache: true`. The client opts out with request-body `extra_headers` or a header the hook maps; mechanism **[TEST S3]**. Chaos and failure tests always skip cache, so a cached answer cannot mask an injected fault.
- Errors must not be cached (a cached 429 would poison repeats). Not stated in docs **[TEST S2]**.
- Cache status visibility: Cloudflare returns `cf-aig-cache-status: HIT|MISS` **[V]**. Whether LiteLLM forwards it (expected as `llm_provider-cf-aig-cache-status`, documented only for another provider **[V]**) and whether a hook can read it **[TEST S2]**. Fallback order: (1) hook reads it; (2) the harness records the response header and the report joins on request id; (3) infer from Cloudflare dashboard counts (aggregate only, flagged as such).
- Cost: a cache hit counts $0 and zero upstream quota.

## 6. Rate limit and budget design

One behavior per control. **Reject** = client gets an error. **Degrade** = client gets a normal 200 from T3.

| ID | Control | Where | Rule (initial values) | On trip |
|---|---|---|---|---|
| C1 | Client rate limit | Hook, in-memory sliding window per client id (`x-client-id` header, else key hash) | 30 requests / 60 s | **Reject** 429 with `Retry-After`; not logged as an error in SLOs |
| C2 | Upstream protection | Cloudflare gateway rate limit (`rate_limiting_limit`, `rate_limiting_interval`, `rate_limiting_technique` **[V]**) | 15 requests / 60 s, sliding (an approximate window, not an exact last-60-s count: A11, spike S10b), below OpenRouter's 20/min | Cloudflare returns 429 → account-level → **Degrade** |
| C3 | Quota guard | Hook; counter in SQLite `quota_state(day_utc, upstream_calls, hyp_spend_usd)` | `UPSTREAM_DAILY_CAP` 40; per-minute 15 | **Degrade**; if T3 is down, clean JSON error |
| C4 | Budget guard (hypothetical) | Hook; same table | `BUDGET_USD_DAILY` (hypothetical, set small so tests can trip it) at `reference_price.json` | **Degrade**; may overshoot by one request |
| C5 | Token ceiling | Hook, FR-10 | `max_tokens` default and cap 256 | Clamp (not reject) |

Counting rule for C3 (amendment A10, replacing A8's "any HTTP response"): +1 only for an attempt on T1 or T2 that returned HTTP 200 and was not a Cloudflare cache HIT. An error response, a call that timed out, a connection that never reached the network and a request Cloudflare refused (its own 429) all count 0. Why: spike S5 read OpenRouter's displayed counter (`GET /api/v1/key`, `free_model_daily_requests.used`) and it moved only on HTTP-200 non-HIT completions (9 to 10 to 12 to 13, n = 4 steps; run ids `m4b-S1b`, `m4b-S3`, `m4b-S10b`) and not on failed attempts. **Risk, acknowledged:** OpenRouter's documentation says failed attempts count toward the 50 **[V]**, and whether its enforcement uses the same number as the displayed counter is not shown. If enforcement counts failures, the local count runs behind; the reconcile below and the cap of 40 of 50 are the margin. The guard cannot know HIT vs MISS *before* the call, so near the cap a would-be HIT is degraded; documented.

Reconcile: at startup and after every 10 counted calls (real mode only) the guard reads `free_model_daily_requests.used` **[V]**; the read is free (11 readings, 0 change) and the counter lags a completed call by 36 to 85 s (S5), so the local count is the one that moves first. The guard keeps the larger of its own count and OpenRouter's (`max(local, used)`), so a call made from outside this gateway (the same key, another tool) still counts. If the read fails, the local count stands. The reset boundary (UTC midnight is assumed) is still to be read once after 00:05 UTC **[TEST S5]**.

Counters are per **mode**: the launcher sets `GATEWAY_DB` from `-Mode` and `-RunId`, and mock runs use a fresh DB each, so they never consume or pollute the real day's quota counter (architecture.md D14). C4 does not create real spend. `hyp_spend_usd` = tokens × reference price of a *named paid model* (frozen in `config/reference_price.json` with date and source). Every report labels it "hypothetical".

Cloudflare Policies / `cf-aig-custom-cost` are **Later** (FR-17). Facts if pursued: a spend cap returns 429, models without known pricing do not count, cached responses skip caps, enforcement fails open, changes take up to 15 minutes, the first published policy makes unmatched requests 403, Free-plan availability not stated **[V]**.

## 7. Observability design

**Source of truth: our SQLite log.** Cloudflare analytics corroborate it.

Row fields (DDL in architecture.md): `request_id`, `ts_utc`, `mode` (`mock|real`), `run_id`, `scenario`, `client_id`, `model_alias`, `tier_served`, `upstream_model`, `http_status`, `success`, `intentional_reject`, `error_class`, `attempts` (JSON list: tier, outcome, ms), `failover_reason`, `routed_around` (0/1: the breaker or a guard sent it straight to T3), `route_reason`, `total_ms`, `serving_attempt_ms`, `failover_ms`, `cache_status` (`HIT|MISS|SKIP|NA|UNKNOWN`), `prompt_tokens`, `completion_tokens`, `cost_actual_usd` (0 for `:free` and Ollama by definition), `cost_hyp_usd`, `quota_used_after`, `breaker_state`, `prompt_hash` (SHA-256; no prompt text), `log_version`.

- `run_id` and `scenario` arrive as client headers `x-run-id`, `x-scenario`; readability in the hook **[TEST S3]**. The hook also forwards `cf-aig-metadata: {"run_id": ..., "scenario": ...}` (≤ 10 entries, 12 KB, string/number/boolean values **[V]**) so Cloudflare dashboards can be filtered to one run. Mechanism **[TEST S3]**.
- Cloudflare side **[V]**: dashboard shows Requests, Token Usage, Costs, Errors, Cached Responses, filterable by provider, model and metadata; **no latency percentiles**; GraphQL data is sampled; log entries carry status, tokens, cost, duration. Free-plan logs: 0.5 GB/day ingest, 7-day retention **[V]** (assumes first gateway created ≥ 2026-09-24, PRD §8). Set `cf-aig-collect-log-payload: false` to keep metadata but drop prompt and response bodies **[V]**.
- Reconciliation per run: `rows == requests sent` (client count); Cloudflare request count == `T1+T2 attempts that reached the network` ± sampling; any mismatch is reported, not hidden.
- `report` prints per-run: SLO table (§8), tier mix, error classes, quota used, `policy_errors`, `log_errors`. The gateway saves the two counters per run id in the `counters` table (amendment B1); an error with no known run is saved under an empty run id and shown on its own line.

## 8. SLOs and measurement definitions

Targets are the PRD's proposed goals. Every value is computed from `results/<run_id>/` with `n`, run id, config hash, pinned model IDs, date. **p95 is printed only when n ≥ 20; below that the report prints max and marks it "indicative"** (a p95 of 10 samples is the maximum). Percentiles are nearest-rank: the smallest sample with at least that share of the samples at or below it (amendment B2).

| SLO | Definition |
|---|---|
| Success | HTTP 200 **and** non-empty `choices[0].message.content` |
| Availability | `successes / (requests − intentional_rejects − caller_errors)`; intentional rejects are C1 429s; caller errors are `error_class` = `caller` (400, 413, 422; amendment M10) |
| Error rate after fallback | `(non-success − intentional_rejects) / (requests − intentional_rejects)` |
| Error rate before fallback | Among requests that were *not* routed around, the share whose first attempt failed. Cross-check by a run with fallbacks disabled (L3) |
| Latency p50 / p95 | `total_ms` of served requests (a tier is recorded; failed and rejected requests are not latencies of an answer), split by tier served, by cache `HIT` vs `MISS` (T1 and T2 only), and warm vs cold T3 (amendment B3) |
| Cache hit rate | `HIT / (HIT + MISS)` over cacheable T1/T2 requests; plus **repeat hit rate** excluding the first occurrence of each `prompt_hash` within the TTL |
| Cost per 1,000 requests | **Actual:** `Σ cost_actual / n × 1000` (expected 0). **Hypothetical:** `Σ cost_hyp / n × 1000`, HIT counted at 0; plus "cost avoided by cache" = Σ tokens of HITs × reference price. Always printed with the reference model name, price and date |
| Failover time | §4.5, computed only over requests that had at least one failed attempt, per failure scenario: p50, max, and n. Requests routed around by the breaker or a guard have a successful first attempt and near-zero failover time; they are reported separately as `routed_around` counts so they cannot dilute the figure |
| Quota efficiency | upstream calls per 100 client requests |
| Gateway overhead | L1 only: `x-litellm-overhead-duration-ms` and own timing, mock upstream |

## 9. Security and secrets

| Secret / identifier | Where it lives | Notes |
|---|---|---|
| `OPENROUTER_API_KEY` | `.env` | Account has no credits, so paid models should fail with 402 rather than charge. The docs read only state that a negative balance returns 402 **[V]**; the rest is **[INF]**. Confirm on the billing page each phase |
| `CF_AIG_TOKEN` (`cf-aig-authorization`) | `.env` | Cloudflare tokens with "AI Gateway Run" are **not** restrictable to one gateway **[V]**: use a dedicated token, never reuse it, and keep no other gateways on the account |
| `CF_API_TOKEN` (setup scripts only) | `.env`, used only by `scripts/` | Minimum scope; revoke after setup if possible |
| `CF_ACCOUNT_ID`, `CF_GATEWAY_ID` | `.env` | Not secrets but kept out of the repo and out of screenshots |
| `LITELLM_MASTER_KEY` | `.env` | Required by FR-1; random, ≥ 32 chars |

Controls: `.env` git-ignored; `.env.example` has placeholders only; `scripts/check_secrets.py` (standard library; patterns for `sk-or-`, `Bearer `, 32+ char hex/base64 tokens, `.env` contents) runs before every commit and in "definition of done"; logs never store `Authorization` or prompt text; proxy bound to `127.0.0.1`; master key required (works without a database **[INF]**, **[TEST S8]**); dependencies pinned; confirm at S8 which outbound hosts LiteLLM contacts (telemetry) with `netstat`/a connection list; screenshot checklist forbids showing account IDs, tokens, or the `.env`. If a key leaks: revoke at OpenRouter/Cloudflare first, then rewrite history.

## 10. Testing strategy

**Layers.** (1) *Unit* (`pytest`): rate limiter, breaker state machine, quota counter, error classifier, percentile and cost math, with a fake clock. (2) *Integration*: gateway + **mock upstream** + real Ollama. (3) *Real-path*: a small, quota-budgeted set through real Cloudflare and OpenRouter. (4) *Load*.

**Mock upstream** = a single-file standard-library HTTP server that imitates the OpenRouter response shape and injects faults (500, 503, 401, 429 with `X-RateLimit-*`, hang, malformed body). T1/T2 point at it in mock mode, so fault tests cost **zero quota** and are repeatable. Mock numbers are labeled "mock upstream", never mixed with real-path numbers.

**Test configuration (so the guards do not sabotage the tests).**
- Every run has `mode=mock` or `mode=real`, recorded in each log row. The launcher derives mode, config file and `GATEWAY_DB` from `-Mode` and `-RunId`; mock runs get a fresh DB each, so mock traffic never touches the real day's quota counter.
- The harness **restarts the gateway for every scenario** with that scenario's overrides (limits, caps, fault targets). A restart also clears the in-memory breakers, so one scenario cannot leak into the next.
- Mock-mode defaults override the guards: `CLIENT_RPM`, `UPSTREAM_RPM_CAP`, `UPSTREAM_DAILY_CAP` and `BUDGET_USD_DAILY` are set high enough never to trip. Only the scenario that tests a control lowers that one control (X3a lowers `CLIENT_RPM`; X7 lowers `UPSTREAM_DAILY_CAP`; X8 lowers `BUDGET_USD_DAILY`).
- In mock mode T3 is a second mock server, except in X6 and L2 where it is the real Ollama model; the real T3 is also exercised by S9. Each run's `run.json` says which (`t3`). Reason and numbers: [amendment-m7.md](amendment-m7.md) C10.
- Real-mode defaults are the values in §4–6. The harness **paces** real requests at ≤ 8 per minute, below the Cloudflare 15/min and client 30/min limits, because it is not yet known whether Cloudflare's limit counts cache HITs (S10).

| ID | Scenario | Faults injected (per tier) | Expected result | n (mock / real) |
|---|---|---|---|---|
| X1 | Wrong API key | Mock 401 on T1 and T2 (same key). Real: invalid `OPENROUTER_API_KEY` | T3 serves. The first request attempts T1 and T2 and opens the `account` breaker; later requests are routed around | 30 / 3 |
| X2 | Model-level timeout | T1 hangs past its timeout, T2 healthy (variant: T1 returns 500) | T2 serves; failover ≈ T1 timeout; no breaker | 20 / — |
| X2b | Both cloud tiers hang | T1 and T2 hang | T3 serves. The first request pays both timeouts and opens the `path` breaker; later requests are routed around | 10 / — |
| X3 | Rate-limit hit | (a) `CLIENT_RPM=5`, 12 requests in 10 s, no faults. (b) Mock 429 with `X-RateLimit-*` on T1 and T2 | (a) 5 × 200, 7 × 429. (b) T3 serves, client sees 200 | 12 / — |
| X4 | Provider outage | Mock 503 on T1 and T2 (variant: closed port) | T3 serves; `path` breaker opens; later requests routed around | 30 / — |
| X5 | Internet off | T1 and T2 unreachable: (a) refused (`api_base` override to `http://127.0.0.1:9`; the same fault as X4's closed-port variant, reported once), (b) blackhole (`api_base` override to a non-routable address), (c) once by hand in real mode with the adapter disabled (scenario X5c, [manual-runs.md](manual-runs.md)) | T3 serves; refused vs blackhole latency compared | 10, 10 / 5 |
| X6 | Total outage | X4 plus Ollama stopped (by hand, [manual-runs.md](manual-runs.md)) | Clean JSON error within the worst-case budget | 5 / — |
| X7 | Quota guard | `UPSTREAM_DAILY_CAP=3`, healthy mock T1, send 8 | 3 served by T1, then T3; 0 further upstream calls | 8 / — |
| X8 | Budget guard | Tiny `BUDGET_USD_DAILY`, healthy mock T1 | Trips within the first requests; then T3 | 8 / — |
| X9 | Cache | Real path on the first tier that answers (T1, else T2; the tier is named in the result, amendment C11); 10 unique prompts (each carries a nonce derived from the run id, so an earlier run's cache entries cannot turn a MISS into a HIT) × 4 sequential sends, paced | Per prompt: MISS then 3 HIT; 10 upstream calls in total | — / 40 |
| X10 | Recovery | X4 fault removed (one gateway start: 2 requests in the outage, then one request every 5 s until T1 serves, then 2 more) | After `BREAKER_S` the probe returns traffic to T1; recovery time is measured from the fault's removal and must not exceed `BREAKER_S` + the probe interval + 5 s | 2 + probes + 2 / — |

**Load tests.** L1 gateway overhead: healthy instant mock T1, n = 200 sent (the first 10 discarded as warm-up), concurrency 4, guards off. L2 T3 sustained: n = 30, concurrency 1 then 2 (2-core CPU). L3 mixed under fault: mock T1 returns 500 for 30% of requests, T2 and T3 healthy, n = 200, run once with fallbacks off (error rate before; `disable_fallbacks: true` in the request body) and once on (after). L4 cache across days: X9 repeated.

**Quota plan.** Real upstream calls ≤ 40 per day, with ≥ 10 margin. Spikes cost about S1a 2, S1b 1, S2 5 (includes an error-not-cached check), S3 5 (the rest on mock), S5 8, S10a 3, S10b 2 ≈ 26 and fit one or two days (S5's reset-boundary reading spans 00:00 UTC). X1 real (≤ 6 attempts) and X9 real (10 calls) fit a second day. Phase 3 real-path runs span several days; each report states that day's upstream-call count.

**Test data.** `harness/prompts.jsonl`: synthetic, no personal data. **Pass/fail** is per scenario with the expected tier and status, plus the measured numbers. A failed expectation is reported as a finding.

## 11. Live-test register (spikes)

Run in this order: S8, S9, S1a, S2, S10a, S3, S4, S1b, S5, S10b. Nothing downstream is documented as working until its spike passes. Where this document says S1 or S10 without a letter, it means both halves.

| ID | Question | Pass | If it fails |
|---|---|---|---|
| S8 | LiteLLM installs and starts on Windows/Python 3.14; `--host 127.0.0.1`; master key without a database; outbound hosts | Proxy answers on loopback with master key | `uv` Python 3.12 venv; if still failing, wrapper design (§4.3) |
| S9 | Ollama CPU numbers: cold load time, warm latency for 64 tokens, RAM, disk | Numbers recorded; sets T3 timeout | Use `qwen2.5-coder:0.5b` (398 MB) |
| S1a | Straight to Cloudflare `/openrouter` on an authenticated gateway: which documented path works; `cf-aig-authorization` accepted; 200 | 200 + entry in Cloudflare log with provider `openrouter` | Direct to OpenRouter; LiteLLM local cache; drop Cloudflare screenshots (PRD §8) |
| S2 | Second identical request is a HIT; header visible at client/hook; errors not cached; TTL honored | HIT visible by one of the §5 methods | Methods 2 or 3 of §5 |
| S10a | Cloudflare gateway rate limit (temporarily lowered to 2 per 60 s so it costs 2–3 calls): returns 429; does it count cache HITs | 429 observed; HIT counting answered | Rely on C3 only; mark C2 "documented, not proven" |
| S3 | Hook mechanics: model rewrite to T3; HTTPException 429 reaches client; read `x-run-id`; inject `cf-aig-metadata` / skip-cache; response-header hook; per-attempt failure hook; failure hook returns the clean JSON error (X6); read `X-RateLimit-Reset`; order of per-attempt log events versus the post-call hook, and finalization when events arrive late | All work | Wrapper design (§4.3) |
| S4 | Which error classes trigger LiteLLM fallback (500, 503, 401, 429, timeout, refused, malformed body); single-deployment cooldown with `disable_cooldowns` | Each → expected tier | Add explicit handling in hook/wrapper |
| S1b | LiteLLM → Cloudflare `/openrouter`: `cf-aig-authorization` via `extra_headers`, value from the environment; 200 | 200 through the proxy + entry in Cloudflare log | As S1a |
| S5 | Quota accounting: does a 401 count; do T1+T2 share the 50/day; does `GET /api/v1/key` cost quota; does `cf-aig-max-attempts: 1` mean "no retry"; reset boundary | Counting rule in §6 matches `/api/v1/key` | Adjust rule; trust OpenRouter's number |
| S10b | Through LiteLLM with the limit lowered again to 2 per 60 s: 3 requests with distinct prompts, not paced; the Cloudflare 429 degrades to T3 | Third request: client sees 200, served by T3 (the window is approximate, A11, so the test does not depend on the exact boundary) | Rely on C3 only; mark C2 "documented, not proven" |

## 12. Technical risks (new beyond PRD §9)

| Risk | Impact | Mitigation |
|---|---|---|
| Hook behavior differs from docs (429 raise, model rewrite, header reads) | Core design changes | S3 first; wrapper fallback already specified |
| LiteLLM default bind `0.0.0.0` exposes the proxy on the LAN | Unauthorized use of keys/quota | `--host 127.0.0.1`, master key, verified in S8 |
| Hidden retries burn the 50/day | Quota gone before tests finish | `num_retries: 0`, `cf-aig-max-attempts: 1`, S5 |
| Cached error responses | Repeated failures served from cache | S2 test; skip-cache in all fault tests |
| In-memory state (limiter, breaker) lost on restart or split across workers | Wrong limits | Single worker; counters persisted in SQLite; breakers reset by design |
| UTC day boundary for OpenRouter is undocumented | Guard resets at the wrong time | Prefer `/api/v1/key` remaining; mark assumption |
| Ollama cold start inflates failover time | Misleading numbers | Report warm vs cold separately; raise keep-alive in tests |
| SQLite concurrent writes from async hooks | Lost or locked rows | WAL mode, one writer queue, `log_errors` counter |
| Free models change or vanish mid-project | Scenario results not comparable | Pin IDs in run metadata; re-check before each run |
| Mock results overstate real-world behavior | Overclaim | Label every number "mock" or "real-path"; real-path set kept as large as quota allows |
| LiteLLM `fallbacks` also retries client-caused 400s | Wasted quota | FR-10 rejects invalid requests pre-call |

## 13. Decisions and PRD amendments (approved 2026-12-07)

1. **Fallback mechanism:** LiteLLM `fallbacks` chain + policy-plugin breaker, not Cloudflare dynamic routes or OpenRouter's `models` array (the only documented way OpenRouter itself would do T1→T2). Reason: observable per attempt, testable with a mock, one component to reason about. Revisit only if S4 fails.
2. **PRD amendment (US2, second bullet):** replace "Account-level failures skip T2 … go straight to T3" with "On the first account-level failure T2 is attempted once and fails fast; the breaker then routes straight to T3 for `BREAKER_S`. T2 shares the OpenRouter account quota." Applied to PRD.md after approval, together with the failover-time rewording below.
   **Also reword the PRD §5 failover-time target:** "≤ 2 s on fast-fail errors" applies to a single failing tier. A first request that hits a path-level fault (internet off, both cloud tiers hanging) can cost both cloud timeouts (40 s initial); the breaker bounds repeats; worst case end to end is 100 s (T1 20 + T2 20 + T3 60). Reported separately.
3. **Initial parameters** (§4–6): timeouts 20/20/60 s, breaker 60 s, cache TTL 3600 s, client limit 30/min, Cloudflare limit 15/min, upstream cap 40/day, `max_tokens` ceiling 256. All env-configurable and tuned from S9 and Phase 3 data.
4. **Hypothetical pricing** frozen per run from OpenRouter's public model list, named in every report.
5. **Mock-first testing:** fault tests use the mock upstream; real-path tests are a small labeled subset.
6. **Implementation-plan amendments P1–P4 (approved 2026-12-07 with `implementation-plan.md`):** P1 splits S1 into S1a (direct to Cloudflare) and S1b (through LiteLLM) and S10 into S10a and S10b, with the order in §11; P2 raises the spike cost to ≈ 26 calls (§10); P3 gives X9 prompts a nonce derived from the run id (§10); P4 adds the mock faults `malformed` and `empty` (architecture §10) and the "Malformed response" row in §4.2.
7. **Amendment P5 (approved and applied 2026-12-07, after Milestone 2):** NFR-1 no longer relies on Cloudflare's "Require provider credentials" (`byok_only`) being on. A request with no provider key was forwarded and refused by OpenRouter, not by Cloudflare (S1a, finding F6), and the dashboard has no such toggle. NFR-1 now rests on what was verified: no provider keys stored in the gateway, "Unified Billing for third-party providers" off, no credits. The same wording change is applied in the PRD (US9 and the "Accidental charge" risk), architecture §8, §11 and §14, and the implementation plan (M2 and §7). Proposal and evidence: `amendment-p5.md`.
8. **Amendment M3 (approved and applied 2026-12-07, after Milestone 3):** FR-10 lists the checks the code makes (string `role`, no streaming, both token keys capped, integer values). Architecture §6, §7 and §10 are aligned to the Milestone 3 code: `classify(status, exc, tier)` with a `local` class, `decide_route` as the pre-call decision, `Attempt` in place of `RequestState`, the `guard_error` route reason, and the mock's stats endpoint, seed and `p` on every mode. Wording that described the project's purpose and audience is replaced by neutral wording in the PRD, TRD, architecture and plan. Proposal: `amendment-m3.md`.
9. **Amendment M10 (approved and applied 2026-12-14, Milestone 10):** availability in §8 also leaves out caller errors (400, 413, 422), and NFR-7 allows `prometheus-client` for the monitoring's exporter only. The monitoring reads the log read-only and changes no gateway behaviour. Spec: `monitoring-spec.md`; amendment: `amendment-m10.md`.

## 14. Glossary additions

- **Hook / plugin:** Python code the proxy calls before and after each request.
- **Circuit breaker:** stops sending traffic to a failing path for a while, then probes it again.
- **Sliding window:** a rate limit counted over "the last N seconds", not fixed clock minutes.
- **Mock upstream:** a fake provider we control, used to cause failures on demand without spending quota.
- **Spike:** a short live experiment that proves or disproves one assumption.
- **WAL (SQLite):** a mode that lets reads and writes overlap safely.
