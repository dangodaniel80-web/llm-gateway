# Screenshot checklist (Milestone 6)

Which Cloudflare and OpenRouter views to capture for the write-up, and what each one proves. Eight cropped images, captured on 2026-12-08 and 2026-12-10, cover every row below (row 6 through the Cost tile of row 1). On
2026-12-07 the Logs view was checked read-only (results in rows 2 and 3 and in rule 4). Evidence
tags as everywhere: **[V]** read in official docs, **[INF]** inferred, **[TEST]** unproven until looked at.

## Rules for every screenshot

1. **Crop out the browser address bar and tab strip.** The dashboard URL contains the account id, and the gateway URL contains the
   account id and the gateway id. Neither is a secret, but both stay out of the repository and out of screenshots (TRD §9).
2. **Blur or crop:** the account name and avatar menu, any email address, the gateway name and id wherever the page prints them, API
   key and token names, organization names on OpenRouter, and the **Location** field of a log entry (it shows where the caller was).
3. **Never open a view that prints a secret:** token pages, the API Keys page, `.env`, the terminal with the launcher environment. The
   client and the gateway never print the master key, so terminal captures of `harness/client.py` output are fine.
4. **Prompt and response bodies must not be visible.** Prompts are synthetic, but free-model data handling is not documented. The
   `cf-aig-collect-log-payload: false` header drops bodies from the log **[V]**. Seen on 2026-12-07 (n = 1 each): the log entry of
   the gateway request `m5-real-001` shows the Request and Response panels as "Not available", while a direct spike call that did not
   send the header (the T2 reasoning-off spike call) shows both bodies. The header is the only known difference, so it is the likely cause
   **[INF]**, not isolated. Direct spike entries still hold prompt text, so never capture the payload tab of those; list views are
   the safe default.
5. **One run id per screenshot set.** Filter to the run, say which run id it is in the caption, and give its mode. Mock traffic never
   reaches Cloudflare, so every dashboard view below is a `real` run.
6. **Caption every image with:** date (UTC), run id, what it proves, and the matching row in `results/<run_id>/summary.json`.

## Views to capture

| # | View | What it proves | Compare with | Status |
|---|---|---|---|---|
| 1 | Gateway **Analytics**: Requests, Errors and Cached Responses for the day | Real traffic went through Cloudflare, and how much was cached | `reconciliation.cloudflare_entries_expected` and `cache.status_counts` in the summary (sampling means a small difference is allowed) | **captured 2026-12-08** (tiles only): `screenshots/analytics-tiles-all-real-runs-2026-12-08.png`. Range last 30 days, the whole gateway, so **all real traffic so far, not one run**: Requests 172, Tokens 3.31k, Cost $0.00, Errors 84, Cached 33. Account and gateway name cropped out. The chart below the tiles and a per-run filter were not captured (whether this view can filter by `run_id` was not tried). Not compared with a summary: it spans several runs |
| 2 | **Logs** filtered by the metadata key `run_id` | One run can be isolated in the dashboard, so the numbers can be checked per run | The run's row count (`cloudflare_entries_expected`) | filter works **[TEST, passed]**: Query Builder, filter key `request.metadata.run_id`, operation equals; counts matched the report for 3 runs (`m5-real-001` 2, `m4b-S3` 6, `m4b-S10b` 4); **captured 2026-12-08**: `screenshots/x9-real-004-logs-filtered-by-run-id-2026-12-08.png`, run `x9-real-004` (real), filter `request.metadata.run_id` equals `x9-real-004`, last 24 hours, newest rows first (04:09:17 UTC back). The search text typed in the box became that filter. Entry count read 2026-12-10: **80** (40 T1 attempts answered 429, 40 T2 answers), equal to `cloudflare_entries_expected` |
| 3 | One **log entry** (list row, not the payload): provider `openrouter`, status, tokens, cost, duration | The request reached the provider with the expected status and zero cost | The row with the same `cf_log_id` when the hook captured it | **captured 2026-12-10**: `screenshots/x9-real-004-entry.png`, run `x9-real-004` (real), request 1: OpenRouter, `nvidia/nemotron-3.5-lightning:free`, HTTP 200, 38 tokens in and 30 out, 1,070 ms, cost shown as `$ -`, bodies "Not available". Also seen: an entry's metadata lists `run_id`, `scenario` and `request_id`; a request Cloudflare refused with error 2003 also carries its metadata |
| 4 | A **cache HIT** entry next to the MISS that filled it (scenario X9) | The cache answered without a second provider call | `cache.hit_rate` and `repeat_hit_rate` | **captured 2026-12-10**: `screenshots/x9-real-004-miss-hit.png`, run `x9-real-004` (real): request 1 at 04:04:26 UTC (MISS, 38 in / 30 out) and request 11 at 04:05:40 UTC (HIT: cache icon, labelled "Cached Response" in the page, no token counts). The gateway log has the same prompt hash for both, MISS then HIT |
| 5 | A **429 with error 2003** (Cloudflare's own rate limit) | The upstream-protection limit is real and the gateway degrades to T3 | S10a and S10b in `docs/spikes.md`; `error_classes` | **captured 2026-12-10** from the 2026-12-07 test: `screenshots/m4b-S10b-429.png`: HTTP 429, endpoint `/`, run `m4b-S10b`. The error code 2003 itself is not in the image (response bodies are not logged); `spikes.md` records it for this request. No limit was changed |
| 6 | Gateway **Costs**: $0.00 | No spend through the gateway | `cost.actual_usd_per_1000` (0) | covered by the Cost tile of the row-1 image ($0.00, all real traffic up to 2026-12-08); no separate Costs view was opened |
| 7 | Gateway **Settings**: caching on (TTL 3600 s), rate limit 15 per 60 s sliding, retry off, Unified Billing for third-party providers off | The controls the design relies on are configured | `config/cloudflare_gateway.json` | **captured 2026-12-10** (viewed only, nothing changed): `screenshots/settings-billing.png` (Unified Billing off for third-party providers and for Workers AI; payload logging on, yet the log entries show bodies as "Not available", likely because of the gateway's per-request header **[INF]**, rule 4) and `screenshots/settings-perf.png` (cache on, 1 hour; rate limit 15 per 60 s, sliding; retry off). These agree with `config/cloudflare_gateway.json` |
| 8 | OpenRouter **Activity** or **Credits**: no credits, no spend | The account stayed at zero spend, and paid models cannot be charged | `docs/spikes.md` section 4 (billing checks) | **captured 2026-12-10**: `screenshots/or-activity.png`, account-wide, past month (2026-11-11 to 2026-12-10): cropped to the totals tiles, because the page also shows the key's label with a masked key: total spend $0.00, 49 requests (the gateway counted 20 on 12-07 and 29 on 12-08), 3.31K tokens. Its 0.0% cache hit rate is OpenRouter's own figure, not the gateway's **[INF]** |

Items 5 and 7 show settings. Looking at them changes nothing; changing them is a Cloudflare setting change and needs approval.

## Fallback if the metadata filter does not work

Not needed today (the filter worked, see row 2); kept in case a later dashboard change breaks it. If the log view cannot be filtered by `run_id` metadata, filter by time window instead (the run's first and last `ts_utc` from
`summary.json`), keep the run isolated by running nothing else on the gateway in that window, and say in each caption that the filter
was a time window, not the metadata key.
