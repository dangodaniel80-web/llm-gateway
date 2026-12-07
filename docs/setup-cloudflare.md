# Cloudflare AI Gateway setup (Milestone 2)

Status: DRAFT, written 2026-12-07 from the current Cloudflare docs (pages under `developers.cloudflare.com/ai-gateway/`: get-started, configuration/authentication, configuration/manage-gateway, features/caching, features/rate-limiting, features/unified-billing, observability/logging, usage/providers/openrouter, reference/pricing). Evidence tags as in the TRD: **[V]** read in those pages, **[INF]** inferred, **[TEST S#]** unproven until the spike passes.

**Secrets stay local.** The Cloudflare token and the OpenRouter key are created by hand and kept in `.env`. On 2026-12-07 the dashboard changes were made (gateway, settings, and the temporary S10a limit), the non-secret account ID, gateway name and a generated master key were written into `.env` by commands that print nothing, and scripts read `.env` inside their own process and printed only filled/empty, lengths or status codes. Desired values are in [`config/cloudflare_gateway.json`](../config/cloudflare_gateway.json). There is no `cf_setup.py`: the dashboard is the method, so no Cloudflare API token with edit rights is needed (leave `CF_API_TOKEN` empty in `.env`).

## 1. Before you start

- A Cloudflare account on the **Free** plan. If you create one, do not add a payment method.
- Never load AI Gateway credits and never choose **Unified billing**. Credits are bought with a card; with none loaded, spend stays $0 **[V]**.
- Which log system you get depends on the account: an account whose first gateway is created on or after 2026-09-24 uses Workers Logs; an older account uses Legacy Logs, with a limit of 100,000 logs on the Free plan **[V]**. Note which one your dashboard shows.

## 2. Create the gateway

1. Log in at `dash.cloudflare.com`, select your account.
2. Go to **AI** > **AI Gateway** > **Create Gateway** **[V]**.
3. **Gateway name:** any name of 64 characters at most; it becomes `CF_GATEWAY_ID`. The gateway ID in URLs is this name **[INF]**; the dashboard shows the exact endpoint, so copy the ID from there.
4. **Workers AI Billing:** **Standard billing** (never Unified billing). We never call Workers AI.
5. **Create**.

## 3. Settings

Open the gateway, then **Settings**. Set exactly these:

| Setting | Value | Why |
|---|---|---|
| Authenticated Gateway | On (already required for new gateways; cannot be turned off later **[V]**) | FR-1, security |
| Cache Responses | On, default TTL **3600 seconds** (1 hour; allowed 60 s to one month **[V]**) | FR-5 |
| Rate-limiting | On: **15** requests per **60** seconds, technique **Sliding** **[V]** | FR-7, control C2 |
| Logs | On | FR-11, observability |
| Retry Requests | **Off** | NFR-2: a hidden retry spends OpenRouter's 50 per day |
| Require provider credentials | **On** (API field `byok_only`) **[V]**. In the dashboard seen 2026-12-07 there is no such toggle; its inverse is **Unified Billing for third-party providers**, on by default for a new gateway: turn it **Off** and save (when off, requests without provider credentials fail). That this equals `byok_only` is **[INF]**; the keyless check on 2026-12-07 did not show it enforcing anything (finding F6). | NFR-1 (amendment P5): not shown to block anything on its own; the real guard is that no provider keys are stored and no credits are loaded |

Leave everything else off or empty: no Provider Keys (we send our own key in the request), no Guardrails, DLP or Logpush, no credits.

## 4. Create the gateway token

1. In the gateway's **Settings**, select **Create authentication token** **[V]**. It has the `Run` permission.
2. Copy it once (it is not shown again) into `.env` as `CF_AIG_TOKEN`.
3. Caution **[V]**: AI Gateway tokens are account-wide. Any token with `Run` can send requests through every gateway in the account. Keep it only in `.env` and never reuse it.

## 5. Identifiers and the OpenRouter key

- `.env`: `CF_ACCOUNT_ID` (dashboard URL or account overview), `CF_GATEWAY_ID` (the gateway name from step 3).
- `.env`: `OPENROUTER_API_KEY`, created at `openrouter.ai/settings/keys`. The OpenRouter account must never have bought credits, so the free-model limits stay at 50 requests per day **[V]**.
- Set `LITELLM_MASTER_KEY` to a random string of at least 32 characters.
- Do not put any of these anywhere but `.env`. The secret scan runs before every commit.

## 6. What happens next (needs approval first)

Each real call counts against OpenRouter's 50 per day (project cap: 40). The cost and what is left that day are stated before a run.

| Spike | What it does | Calls |
|---|---|---|
| S1a | One request straight to `https://gateway.ai.cloudflare.com/v1/{account}/{gateway}/openrouter`, trying `…/v1/chat/completions` and `…/chat/completions` (the docs show both). Headers: `cf-aig-authorization: Bearer <token>`, `Authorization: Bearer <OpenRouter key>`, `cf-aig-max-attempts: 1` | ≈ 2 |
| S2 | The same request twice (MISS then HIT via `cf-aig-cache-status`), then `cf-aig-skip-cache: true`, then an error response sent twice to see if errors are cached | ≈ 5 |
| S10a | The rate limit is lowered to 2 per 60 s (done in the dashboard on 2026-12-07); a request trips it and a repeat shows whether cache hits count; the limit is restored to 15 per 60 s | ≈ 3 |

Spike scripts use the `requests` package already installed with LiteLLM, because Python's standard library cannot verify the Cloudflare certificate chain on this machine (finding F2 in `docs/spikes.md`). They read the keys from the environment and never print them.

## 7. Known risks

- **Require provider credentials versus OpenRouter [S1a, 2026-12-07].** With the setting on (Unified Billing for third-party providers off), a request carrying the OpenRouter key in `Authorization` returned 200 on `/v1/chat/completions`; no error 2044 appeared. A request with **no** credentials was not refused by Cloudflare: it was forwarded and OpenRouter answered 401 (finding F6), so the toggle is not shown to enforce `byok_only`. Nothing can be billed anyway, because no provider keys are stored (Provider Keys tab) and no credits are loaded.
- **Path ambiguity [S1a, 2026-12-07].** `…/openrouter/v1/chat/completions` returned 200 and a Cloudflare log entry with provider OpenRouter. `…/openrouter/chat/completions` also reached OpenRouter but has no 200 on record. Use the `/v1` path.
- **Rate-limit semantics [S10a, 2026-12-07].** At 2 per 60 s the result is consistent with a cache HIT not counting (n = 1, requests about 1 s apart, so lag or an off-by-one is not excluded); the third distinct request got 429, error 2003 "Rate limited", and a request 65 s later passed. Still **[TEST]**: how a sliding window is measured.
- **Logs on a Free plan.** Seen 2026-12-07 and not reconciled: **Settings** shows a log retention of 100,000 logs with "Delete oldest logs" (the Legacy Logs description), while the **Logs** page shows a Workers Free notice of 0.5 GB of observability data per day, after which new events are not stored until 00:00 UTC. So the regime is not settled. Log usage so far was not measured; check the notice again before the large runs (L1 to L4).

## 8. After the spikes

Billing check: **Billing** shows no charges and a credit balance of zero. Add the result to `docs/spikes.md` (§4) and `docs/spikes.md` (§1, S1a, S2, S10a).

To remove everything later: AI Gateway > your gateway > **Settings** > **Delete Gateway** (permanent **[V]**), then revoke the token.
