# Amendment proposal P5: how NFR-1 is met (replaces "`byok_only` on")

Status: **APPROVED and APPLIED 2026-12-07**, after Milestone 2. Applied exactly as the table in §2 reads: TRD NFR-1 plus a new §13 item 7 and a status-line mention, PRD US9 and the "Accidental charge" risk, architecture §8, §11 and the §14 note, implementation plan (status line, M2 row, M2 tasks, M2 billing check, M2 Done list, a P5 row in §7). Evidence tags as in the TRD.

## 1. Why

The approved documents say Cloudflare's "Require provider credentials" (`byok_only`) is **on** and use it as the control that keeps spend at $0 (NFR-1). Milestone 2 found:

- The dashboard has no such toggle (seen 2026-12-07). Its nearest control is **Unified Billing for third-party providers**, which was **on** for a new gateway; it was turned off **[V]**.
- A request with no `Authorization` header was **not** refused by Cloudflare. It was forwarded and OpenRouter answered 401. No error 2044 appeared in any call **[TEST S1a, n = 1]**.
- The Provider Keys tab shows "No provider keys configured", and no credits were ever loaded **[V]**. Billing was reported at $0.

So the claim "`byok_only` on **[V]**" is not supported, and the toggle is not shown to enforce anything. Spend is still $0 for a different reason: with no stored key and no credits, nothing in Cloudflare can pay for a request. That last step is **[INF]** (from the absence of keys and credits).

Evidence: `docs/spikes.md` S1a and finding F6.

## 2. Proposed text

Each row is the current text and the proposed replacement. `X` stands for: *no provider keys stored in the gateway, "Unified Billing for third-party providers" off, no credits loaded*.

| File and place | Current | Proposed |
|---|---|---|
| `docs/TRD.md` line 38, NFR-1 | ``Cloudflare "Require provider credentials" (`byok_only`) on **[V]**.`` | ``No provider keys stored in the Cloudflare gateway and "Unified Billing for third-party providers" off **[V]** (dashboard, 2026-12-07). The `byok_only` field is not settable in the dashboard and its enforcement was not shown (S1a, F6).`` |
| `docs/PRD.md` line 106 | `- Cloudflare "Require provider credentials" is on, no credits are loaded, no card is required.` | `- No provider keys are stored in the Cloudflare gateway, "Unified Billing for third-party providers" is off, no credits are loaded, no card is required.` |
| `docs/PRD.md` line 146, risk "Accidental charge" | `"Require provider credentials" on, no credits, no card, no Guardrails/Logpush; check billing pages each phase` | `X, no card, no Guardrails/Logpush; check the Provider Keys tab and the billing pages each phase` |
| `docs/architecture.md` line 277 | ``(cache TTL, rate limit, `byok_only`) for `cf_setup.py` `` | `(cache TTL, rate limit, billing toggle) as the reference for the dashboard steps` (this line also still mentions `cf_setup.py`, which was dropped) |
| `docs/architecture.md` line 367 | `` `byok_only` on; no policies, no credits, no Guardrails, no Logpush`` | `no provider keys stored; "Unified Billing for third-party providers" off; no policies, no credits, no Guardrails, no Logpush` |
| `docs/implementation-plan.md` line 27, M2 row | ``Authenticated gateway with cache, rate limit, `byok_only`; pass-through proven`` | `Authenticated gateway with cache, rate limit, no stored keys; pass-through proven` |
| `docs/implementation-plan.md` line 88, M2 tasks | `"Require provider credentials" on, no credits, no card.` | `"Unified Billing for third-party providers" off, no provider keys, no credits, no card.` |
| `docs/implementation-plan.md` line 93, M2 billing check | ``Billing check: no charges, no credits, `byok_only` on.`` | `Billing check: no charges, no credits, Provider Keys tab empty, both Unified Billing switches off.` |
| Project rules, Never list | ``…or turn off `byok_only`.`` | `…or add a provider key to the Cloudflare gateway, or turn "Unified Billing for third-party providers" back on.` |

`config/cloudflare_gateway.json` and `docs/setup-cloudflare.md` already say this (they are not approved specs), so they need no change.

## 3. What does not change

- Spend stays $0; the plugin's budget guard (C4), quota guard (C3), rate limits (C1, C2), the `max_tokens` ceiling (C5) and the no-retry rule are untouched.
- Every request still carries the OpenRouter key in `Authorization` from the environment.

## 4. Options considered

1. **This proposal (recommended).** State what was verified, and keep the real guard: nothing stored, nothing loaded, billing checked each phase.
2. **Set `byok_only` through the Cloudflare API.** It would need an API token with edit rights. Those tokens are account-wide, and the design avoids creating one. It has not been checked whether the API field behaves any differently from the toggle **[INF]**. Not recommended.
3. **Leave the text and add a caveat.** Keeps an unverified **[V]** in NFR-1, which breaks the rule that a tag is never promoted without evidence. Rejected.

## 5. Open points

- The billing check was reported, not independently verified. Only the Provider Keys tab and the Settings switches were read (`docs/spikes.md` §4).
- One keyless request (n = 1). If OpenRouter's behaviour on a missing key changes, the 401 changes; none of the guards above depend on it.
