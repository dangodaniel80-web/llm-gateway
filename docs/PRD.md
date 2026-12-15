# PRD: Multi-Provider LLM Gateway with Fallback Routing and Cost Controls

Status: APPROVED 2026-12-07; amended the same day per TRD §13 · Owner: project owner (single developer)
Basis: Phase 0 verified-facts review (official docs read 2026-12-07). Anything not verified is marked **[ASSUMPTION]** or **[TEST LIVE]**. Technical terms are explained in the glossary (§10).

## 1. Problem

Apps that call one LLM provider directly inherit that provider's failures and limits, and usually cannot see what they cost or how they fail.

| Pain | Concrete instance in this project's free-tier setup |
|---|---|
| **Provider outages** | A single OpenRouter model or the internet link goes down and every request fails. |
| **Rate limits** | OpenRouter free models allow 20 requests/min and **50 requests/day** (no credits ever bought). Failed attempts count toward the daily cap. |
| **Runaway cost** | Nothing stops a loop or a bad client from burning quota (free tier) or money (any paid model added later). |
| **No visibility** | Direct calls give no latency, error-rate, token or spend history unless you build it. Cloudflare's dashboard has no p50/p95, and Free-plan logs keep 7 days. |

## 2. Who it is for

- **Primary: the project owner**, one developer operating the gateway on one Windows laptop (Intel i5-6200U, 7.9 GB RAM, no discrete GPU).
- **Secondary: readers** (engineers) who read the README, diagrams, runbook and measured results. They never run it.
- **Tertiary: small-app developers** who want one OpenAI-compatible URL in front of free models. Not designed for beyond the owner.

## 3. Goals

| ID | Goal |
|---|---|
| G1 | One stable OpenAI-compatible endpoint and one model alias; clients never change when providers change. |
| G2 | Automatic failover across three tiers: T1 primary cloud model, T2 secondary cloud model, T3 local Ollama model. |
| G3 | Cache repeated identical prompts to cut latency and upstream quota use. |
| G4 | Enforce a client-facing request rate limit and an upstream budget guard (dollar-equivalent and daily upstream-call quota). |
| G5 | Log every request that reaches the gateway endpoint: latency, status, tokens, tier served, cache status, estimated spend, failover reason. (Where this runs is confirmed in §8.) |
| G6 | Prove it with a repeatable failure and load harness and report only measured numbers, weaknesses included. |
| G7 | **Actual spend stays $0.00.** Hard constraint, not a target. |

## 4. Non-goals

- No hosted or public endpoint. The gateway is reachable at `localhost` while the laptop runs it. No gateway-level high availability.
- No UI for the gateway itself. Cloudflare's dashboard, our own SQLite log and scripts, and the Milestone 10 monitoring (Prometheus, Alertmanager, an optional local Grafana dashboard) are the observability surface (amendment M10). (So `design-system.md` is skipped.)
- No paid models, purchased credits, Cloudflare Unified Billing, Guardrails, Logpush or Helicone.
- No multi-tenant auth, user management, or per-user billing.
- No semantic caching. Caching is exact-match only (Cloudflare's behavior).
- No streaming guarantees in MVP. Non-streaming requests first.
- No claim of production SLAs. Results describe this laptop, these free models, and the stated sample sizes.
- No personal or sensitive data in prompts. Free-model data handling is not documented, so all test prompts are synthetic.

## 5. Success metrics

Targets are **proposed goals, not results**. Phase 3 reports what was measured, with sample size `n`, even if a target is missed. Final definitions and formulas go in TRD.md.

| Metric | Proposed target | How measured |
|---|---|---|
| Client-visible success rate during injected primary failure | ≥ 95% (HTTP 200 with non-empty completion) | Harness, per scenario, `n` reported |
| Failover time (first failed attempt to T1 until first request to the next tier), **retries included** | ≤ 2 s when a single tier fails fast with an HTTP error; equals the configured timeout on timeouts. A refused connection is not fast on Windows: it costs about 4 s per attempt (spike F12, mock; amendment A6). A first request that hits a path-level fault (internet off, both cloud tiers hanging) can cost both cloud timeouts (40 s initially; worst case end to end 100 s); the circuit breaker bounds repeats, and these cases are reported separately. Retries are 0 (TRD). | Own log timestamps |
| Latency p50 / p95 per tier and for cache hit vs miss | Report only; hit p50 below miss p50 | Own log (Cloudflare shows no percentiles) |
| Cache hit rate on repeated identical prompts (first occurrence excluded) | ≥ 90% | `cf-aig-cache-status` in own log, cross-checked in Cloudflare dashboard |
| Error rate before vs after fallback | Report only | Harness: fallback disabled vs enabled |
| Client-facing rate-limit enforcement | 100% of over-limit client requests get 429 | Harness |
| Quota-guard behavior | After the guard trips, 0 calls sent upstream; 100% of requests served by T3 or a clean JSON error | Own log + OpenRouter key usage endpoint |
| Quota-guard safety | 0 unplanned OpenRouter daily-cap 429s in non-chaos runs | Own log + OpenRouter key usage endpoint |
| Log completeness | 100%: log rows = requests sent to the endpoint | Harness reconciliation |
| Tokens and spend | Tokens per tier; **actual $0.00**; hypothetical cost per 1,000 requests labelled with the named paid model and price used | Own log + billing pages show no charges |
| Reproducibility | One documented command per scenario from a clean clone writes results to `results/` with a run id | Manual check |

## 6. User stories and acceptance criteria

Priority: **MVP** or **Later**.

**US1 (MVP). Single endpoint.** As the operator, I point any OpenAI-compatible client at one URL and one model name.
- `POST /v1/chat/completions` with model `gateway-default` returns 200 and an OpenAI-shaped body.
- The tier that served the request is recorded in the log.

**US2 (MVP). Cloud-to-cloud failover.** When T1 fails at the *model* level (model down, model error, timeout), T2 serves the request.
- An injected model-level T1 failure still yields HTTP 200 from T2; the log shows `tier=T2` and a `failover_reason`.
- **Account-level failures cost one extra T2 attempt.** T1 and T2 use the same OpenRouter key, and the free-model limits appear to be account-wide (the limits page keys them to credits purchased, not to a model; confirm live). On the first account-level failure (bad key, account-level 429, daily cap, OpenRouter outage) T2 is attempted once and fails fast; the circuit breaker then routes straight to T3 for `BREAKER_S` seconds. T2 calls draw on the same 50/day.
- Which component performs the T1→T2 hop is decided after a live test **[TEST LIVE]**. Candidates: LiteLLM `fallbacks`; OpenRouter's `models` array (the only documented mechanism that includes OpenRouter); a Cloudflare dynamic route or model alias.

**US3 (MVP). Local failover.** When the internet or OpenRouter is unreachable, Ollama serves the request.
- With the network blocked, the request returns 200 from T3 and the log shows `tier=T3`.
- If T3 is also down, the client gets a clean JSON error within the timeout, not a hang.

**US4 (MVP). Caching.** An identical repeated request is served from cache.
- The second identical request reports `cf-aig-cache-status: HIT`, uses no OpenRouter quota, and is faster than the first. (Whether the header is visible through LiteLLM is **[TEST LIVE]**.)
- `cf-aig-skip-cache` forces a miss.
- Only exact repeats hit (semantic matches do not).

**US5 (MVP). Rate limits, one behavior each.**
- **Client-facing limit:** a client exceeding the configured requests-per-window gets a 429 from the gateway entry point. It is enforced at the endpoint, not in a client script. Mechanism **[TEST LIVE]**: LiteLLM rate limiting without a database was a summary-only claim in Phase 0; the fallback is a thin wrapper in front.
- **Upstream-protection limit:** the Cloudflare gateway limit (and any other upstream 429) is an upstream error. LiteLLM's fallbacks cover 429, so the request degrades to T3 and the client sees 200 from T3, not a 429.
- Both behaviors, and the configured limit and window, are in the README.

**US6 (MVP). Quota and budget guard (client-side).** The gateway stops spending before a limit is hit, and degrades rather than rejects.
- A daily upstream-call cap (set below OpenRouter's 50) is enforced inside the gateway. At the cap, requests go to T3; if T3 is unavailable, the client gets a clean JSON error. 0 calls are sent upstream after the trip.
- A dollar-equivalent budget (tokens × a named reference price; hypothetical, since actual spend is $0) is enforced by the same guard with the same degrade-to-T3 behavior. The Cloudflare Policy version is US11 (Later).

**US7 (MVP). Observability.** Every request that reaches the endpoint is logged and summarized.
- Each row has: timestamp, request id, tier, status, latency ms, prompt/completion tokens, cache status, estimated cost, failover reason.
- A summary script outputs p50/p95, error rate, hit rate, cost per 1,000 requests, and tier mix.
- Cloudflare AI Gateway analytics is connected and a screenshot checklist exists.

**US8 (MVP). Chaos and load harness.** I can reproduce every claimed number.
- Scenarios: wrong API key, forced timeout, rate-limit hit, provider outage, internet off, plus a repeatable load run sized to the daily quota.
- Each scenario writes a results file with run id, `n`, pass/fail and metrics.

**US9 (MVP). Safe by default.** No secret or surprise charge can reach the repo or the bill.
- Keys live only in `.env` (git-ignored); `.env.example` has placeholders; a secret scan passes before every commit.
- No provider keys are stored in the Cloudflare gateway, "Unified Billing for third-party providers" is off, no credits are loaded, no card is required (amendment P5).

**US10 (MVP). Traceable results.** Every public claim is traceable.
- README and write-ups contain only numbers linked to a run id.

**US11 (Later). Hard budget cap in Cloudflare.** A Cloudflare Policy returns 429 over a dollar cap (an upstream error, so LiteLLM degrades to T3).
- Needs a live test that Policies and `cf-aig-custom-cost` work on Free with free models. If they do, this replaces the client-side dollar guard in US6.

**US12 (Later). Streaming** through all three tiers, including failover before the first chunk.

## 7. MVP vs later

**MVP:** LiteLLM proxy as the stable endpoint; Cloudflare AI Gateway in the cloud path with caching and its upstream rate limit; two free OpenRouter models plus local Ollama (`qwen2.5-coder:1.5b`); client-facing rate limit; client-side quota and budget guard; own SQLite request log; Python client and summary scripts; chaos and load harness; README with Mermaid diagrams; runbook.

**Later (cut first if time is short, in this order):** streaming; Cloudflare Policies hard cap; Cloudflare dynamic-route or alias fallback (LiteLLM does all fallback instead); second cloud provider (Workers AI or Google AI Studio, not verified); Cloudflare GraphQL export; Docker packaging; CI.

## 8. Assumptions and open questions

Phase 0 questions the owner did not answer are treated as assumptions below.

- **[ASSUMPTION]** The Cloudflare gateway is the account's first and was created after 2026-09-24, so logs use Workers Logs (0.5 GB/day ingest, 7-day retention on Free).
- **[ASSUMPTION]** Cloud tiers T1 and T2 are two different free OpenRouter models. A second cloud provider was not checked, so "multi-provider" in MVP means multiple models behind OpenRouter plus a local provider. Candidate IDs are pinned in TRD after re-checking OpenRouter's live list.
- **[ASSUMPTION]** `qwen2.5-coder:1.5b` (986 MB) is the local model (owner approved the Phase 0 recommendation). Disk (11.3 GB free on C:) is the binding limit; whether another drive exists is unanswered.
- **[ASSUMPTION]** LiteLLM runs on Windows with Python 3.14. Fallback: a `uv`-managed Python 3.12 environment.
- **[TEST LIVE, load-bearing]** LiteLLM → Cloudflare `/openrouter` pass-through on an authenticated gateway. The docs disagree on the path (`/chat/completions` vs `/v1/chat/completions`) and the OpenRouter page does not mention `cf-aig-authorization`. If it fails, caching, the Cloudflare rate limit and Cloudflare analytics lose their mechanism. Fallback: LiteLLM's local in-memory cache plus our own log, and the Cloudflare dashboard screenshots are dropped from the write-ups.
- **[TEST LIVE]** Where logging and guards run. LiteLLM callbacks/hooks were not verified. "Every request is logged" holds for all traffic only if they run inside the endpoint (LiteLLM hooks, or a thin wrapper in front of LiteLLM). If neither works, the claim narrows to "requests sent through our scripts" and is stated that way.
- **[TEST LIVE]** Whether Cloudflare can route to OpenRouter in dynamic routes or aliases; which error codes trigger Cloudflare fallback; whether Policies and custom cost work on Free; whether streaming responses are cached; whether OpenRouter's free-model limits are account-wide.

## 9. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| LiteLLM → Cloudflare `/openrouter` pass-through fails or mismatches the docs | No Cloudflare cache, limit or analytics | Test first in Milestone 2; fallback in §8 |
| Cloudflare docs and features changed recently (spend limits deprecated 2026-12-04; logging regime changed 2026-09-24); pages contradict each other | Config that worked in docs fails live | Verify every setting with a live request before documenting it; record doc date |
| OpenRouter free cap of 50/day (failed attempts count; T1 and T2 likely share it) | Small samples; load tests limited | Plan calls per day; cache hits and Ollama cost no quota; run Phase 3 over several days; report `n` |
| Free-model list is volatile (the web page and the API list differ) | Pinned model disappears | Model IDs in env/config; re-check before each Phase 3 run |
| Local model is slow on 2 cores, CPU-only | Failover latency high; timeouts | Smallest useful model; measure; report honestly; set timeouts from measurement |
| Disk fills (11.3 GB free) | Ollama install or model pull fails | Check free space first; relocate with `OLLAMA_MODELS` |
| Cloudflare cannot do OpenRouter fallback | Planned Cloudflare-side failover impossible | LiteLLM does all fallback; Cloudflare keeps cache, limits, analytics |
| Cloudflare Policies unusable on Free or ignore free models | No Cloudflare-side hard cap | Client-side guard (already MVP) |
| Accidental charge | Violates G7 | No provider keys stored in the gateway, "Unified Billing for third-party providers" off, no credits, no card, no Guardrails/Logpush; check the Provider Keys tab and the billing pages each phase |
| Secret leak | Account abuse | `.env`, `.gitignore`, secret scan, no keys in logs |
| Free-model prompt retention unknown | Privacy | Synthetic prompts only |
| Small `n` makes metrics look more precise than they are | Misleading claims | Report `n`, ranges and run ids; no extrapolation |
| Laptop is a single point of failure | Gateway down when the PC is off | Declared non-goal |

## 10. Glossary

- **Tier (T1/T2/T3):** the order in which the gateway tries models: primary cloud, secondary cloud, local.
- **Failover / fallback:** automatically retrying a request on the next tier when the current one fails.
- **p50 / p95:** the latency that 50% / 95% of requests beat. p95 shows the slow tail.
- **429:** HTTP status "too many requests". Also what a rate limit or spend cap returns.
- **Rate limit vs budget:** a rate limit caps requests per time window; a budget caps total cost or quota.
- **Exact-match cache:** a stored answer reused only when the new request is byte-for-byte identical.
- **BYOK (bring your own key):** you supply the provider key, so the provider bills you directly (here, nothing, because the models are free).
- **Token:** the unit LLMs read and write (roughly three-quarters of an English word); cost and limits are counted in tokens.
