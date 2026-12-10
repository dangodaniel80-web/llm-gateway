# Incident 001: both cloud models down, then back (simulated)

**Simulated, mock.** A fake upstream on this machine returned 503 for both cloud models (T1 and T2) and then recovered. The
local tier (T3) was a mock server too (amendment C10). Run `x10-mock-001`, 2026-12-07, 17 requests, verdict PASS. It shows how
the gateway behaves, not how a real provider fails. Request timings come from the run's database (`data/`, not committed); the
verdict is in `results/x10-mock-001/`.

## Summary

Both cloud tiers failed. The first request tried both and was served by T3. The gateway then stopped calling the cloud for
60 seconds, and one probe request brought it back. All 17 requests were answered with 200.

## Timeline

| Seconds from the first request | Event |
|---|---|
| 0.0 | Request 1: T1 answers 503 (325 ms), T2 503 (10 ms), T3 serves (102 ms). The `path` breaker opens. 551 ms in all |
| 0.6 | Request 2 goes straight to T3 (`breaker_path`, 20 ms). The fake upstream is then made healthy again |
| 0.6 to 55.7 | 12 more requests, one every 5 s, all routed to T3 (20 to 105 ms) |
| 60.6 | Request 15 is the probe: T1 answers (25 ms) and the breaker closes |
| 60.7 | Requests 16 and 17 are served by T1 |

## Impact

No request failed. T3 answered 14 of 17 requests, 12 of them after the upstream was already healthy. With the real local model
(`qwen2.5-coder:1.5b`) those answers would come from a much smaller model than the cloud tiers.

## Detection

The gateway has no alerting. The outage shows only in the request log (`route_reason` = `breaker_path`, `breaker_state`) and
in the report's "Routed around" line.

## Mitigation

Automatic: when both cloud tiers fail in one request, and neither failure is the account's (401, 402, 403, most 429s) or the
caller's (400, 413, 422), the `path` breaker skips them for `BREAKER_S` (60 s), then lets one request through as a probe. An
account failure opens the separate `account` breaker instead.

## Lessons

- Only the first request paid for the failure: 449 ms of failover. The 13 after it never touched the dead tiers.
- Recovery took 60.1 s from the moment the upstream was healthy again. That is the price of the 60 s breaker. A shorter time
  returns sooner and sends more requests into an upstream that is still down. The default is unchanged.
- Nobody would have known without reading the log.

## The same kind of fault on the real path

Run `x1r-real-002` (real, 3 requests, 2026-12-10) used a made-up OpenRouter key. Request 1 got 401 from T1 (748 ms) and from T2
(333 ms), and T3 served it, 10,157 ms in all; the `account` breaker opened, and requests 2 and 3 skipped the cloud (2,906 and
2,963 ms). No call counted against the quota. The slow first T3 answer (8,917 ms) is consistent with the model loading
(spike S9) **[INF]**.
