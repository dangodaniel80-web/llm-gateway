# Amendment M3 (2026-12-07): APPROVED and APPLIED

Part A lists where the Milestone 3 code differed from the spec text. Part B is a requested wording change. Both were approved on 2026-12-07. They are applied in TRD FR-10 and §13 item 8, architecture §6, §7, §10, §11 and §14, the PRD, and the implementation plan (M3 done criteria ticked, M9, §6, §7).

## Part A. Where the code differs from the spec

| # | Spec text | What Milestone 3 built | Why | Proposed spec text |
|---|---|---|---|---|
| A1 | Architecture §6: `classify(status, exc, headers)` returns model, path, account or caller | `classify(status, exc=None, tier="T1")`; also returns `local` for any T3 failure | TRD §4.2 already has a Local class, and the architecture list omitted it. `headers` has no use until S3 or S4 shows a 429 hold needs `X-RateLimit-Reset`. Exception names are matched as strings because core cannot import litellm **[TEST S4]** | `classify(status, exc, tier)` returns model, path, account, caller or local |
| A2 | Architecture §6: `QuotaGuard.check() -> RouteDecision` | `QuotaGuard.check()` and `BudgetGuard.check()` return a reason or `None`; `decide_route(quota, budget, path, account) -> RouteDecision` combines them | One place for the precedence (quota, budget, path breaker, account breaker), for the NFR-5 rule (a guard error routes to T3), and for claiming the half-open probe only when the request really goes upstream | Describe `decide_route` as the pre-call decision |
| A3 | Architecture §7 and TRD §7: `route_reason` values | Adds `guard_error`. `schema.sql` differs from the §7 DDL in that comment only; the column has no CHECK | NFR-5 needs a recorded reason when a guard fails | Add `guard_error` to the list |
| A4 | Architecture §6: `RequestState` in core | `Attempt` and `RequestRecord.apply_attempts` in core; the in-flight dict is hook-side (Milestone 4) | The attempt list is the testable part; the dict depends on LiteLLM metadata **[TEST S3]** | Replace `RequestState` by `Attempt` |
| A5 | Architecture §10: mock admin "accepted from loopback only"; admin is `POST /__admin/fault` | The server binds `127.0.0.1` only and does no per-request address check. Adds `GET /__admin/stats`, `--seed`, `--hang-s`, and `p` on every mode (default 1.0; `flaky` is a 500 with default `p` 0.5) | Binding enforces loopback. X7 needs the stats call to show "0 further upstream calls". NFR-6 needs seeded faults | Add these to §10 |
| A6 | FR-10: non-empty `messages`, known alias, `max_tokens` defaulted and capped | Also rejects `stream: true`, a message without a string `role`, and a non-integer or non-positive token value. Only `gateway-default` is a client-callable alias | FR-1 says non-streaming; `gateway-t2` and `gateway-t3` are internal tiers | Add these three checks to FR-10 |

**Carried forward, not built in Milestone 3**

| Item | Where | Needs |
|---|---|---|
| Both T1 and T2 failing in one request opens the `path` breaker (TRD §4.2). It will be a small pure function in core, with tests, written in Milestone 4 | TRD §4.2, §4.4 | S4 for the exception names |
| Daily-cap 429 keeps the breaker open until `GET /api/v1/key` shows quota again; reconciliation against `free_model_daily_requests` | TRD §4.4, §6 | S5 |
| `incomplete_rows` counter, 2 s finalization window, in-flight sweep | Architecture §6 | Hook code, S3 |

## Part B. Requested wording (2026-12-07)

The project's purpose was to be described neutrally. That was done first in the files that are not approved specs: `config/cloudflare_gateway.json`, `docs/setup-cloudflare.md`, `docs/settings.md`, `docs/spikes.md`. The gateway is now referred to only as `CF_GATEWAY_ID`.

The gateway that already exists in the Cloudflare account was created under a name that the repository no longer repeats. Renaming it is an optional Cloudflare change; whether Cloudflare allows renaming a gateway id has not been checked.

The approved specs carried the same wording, and are now approved to change. Each row is what was changed.

| File | Lines | Proposed |
|---|---|---|
| `docs/PRD.md` | 19 | Delete the clause that gave a purpose for the owner's use |
| `docs/PRD.md` | 20 | "Secondary: readers (engineers) who read the README, diagrams, runbook and measured results. They never run it." |
| `docs/PRD.md` | 108, 109 | Retitle US10 "Traceable results"; "README and write-ups contain only numbers linked to a run id" |
| `docs/PRD.md` | 130, 149 | "dropped from the write-ups"; risk row "Misleading claims" |
| `docs/TRD.md` | 235 | Risk row "Overclaim" |
| `docs/architecture.md` | 367 | "the gateway named in `CF_GATEWAY_ID`" |
| `docs/implementation-plan.md` | 20, 34, 199 | Milestone 9 becomes "Documentation package" |
| `docs/implementation-plan.md` | 34, 201, 237 | Remove the bullet-point, social-post and Q&A deliverables from the plan. They are kept outside the repository: they are produced in Milestone 9 in the git-ignored `private/` folder (now in `.gitignore`), and the plan no longer lists them |
| `docs/implementation-plan.md` | 88 | "the gateway named in `CF_GATEWAY_ID`" |

Nothing has been committed, so no history carries the old wording.
