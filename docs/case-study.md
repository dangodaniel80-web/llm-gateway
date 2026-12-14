# Case study: an LLM gateway on free tiers

## Problem

A program that depends on one free model fails when that model is throttled or down, and free quotas are small (OpenRouter
allows 50 free-model calls a day). The goal: one endpoint that keeps answering, spends nothing, and says what happened.

## Constraints

No money, one 8 GB Windows machine, no hidden retries (each would spend quota), and no published number without a recorded
run.

## Design

- LiteLLM Proxy as the endpoint, with a small policy plugin. The rules live in `gateway/gateway_core.py`, which does not
  import LiteLLM and is unit tested with a fake clock.
- Cloudflare AI Gateway in front of OpenRouter for caching and logs.
- Three tiers: two free cloud models, then a local one.
- Two breakers: one for a dead network path, one for the account (key, credits, rate limit). A provider throttling its own
  model opens neither.
- Guards for the client rate, the upstream rate, the daily quota, a hypothetical budget and the reply length. A guard that
  fails sends the request to the local model.
- One SQLite row per request, with a hash instead of the prompt.

The diagram is in the [README](../README.md); the detail is in [architecture.md](architecture.md).

## How it was tested

Live spikes first, for the behaviour the design depended on ([spikes.md](spikes.md)). Then unit tests, a fake upstream that
injects faults, chaos scenarios and load tests in mock mode, and a few real runs within the quota.

## What was measured

| Question | Answer | Run id |
|---|---|---|
| Does failover hide errors? | With 30% of T1 requests failing: 60 of 200 errors without fallbacks, 0 with (mock) | `l3off-mock-001`, `l3on-mock-001` |
| What does the gateway add? | p50 56 ms, p95 111 ms of overhead (mock, n = 190) | `l1-mock-002` |
| How long is a failover? | At most 347 ms after an error; about 20 s when T1 hangs; 8,929 ms on a refused connection (mock) | `x2v-mock-001`, `x2-mock-002`, `x5a-mock-001` |
| Does it recover? | Back on T1 60.1 s after the fault was removed (mock) | `x10-mock-001` |
| Does the cache save calls? | Yes in one run: 10 upstream calls for 40 requests (real) | `x9-real-004` |
| What did it cost? | $0.00 on both billing pages, read 2026-12-10 | [results.md](results.md) |

## What went wrong

- **The cache check passed in one of five judged real runs.** Two runs failed because both cloud tiers timed out. In the
  last two, the first model came back partway through, and the answer cached from the second was not used for it. The check
  assumed one model serves a whole run. A changed rule is proposed (C13, [amendment-m7.md](amendment-m7.md)) and not
  applied: it was written after seeing the failures and would turn both into passes.
- **Our own protection stopped our own test.** The Cloudflare limit of 15 requests a minute refused calls in `x9-real-005` and
  `x9-real-007`, because a throttled T1 makes two log entries per request. The failure was first blamed on the second model;
  reading the log entries showed otherwise. The harness now paces real runs at 6 a minute.
- **A health check could have spent quota out of sight.** Following the runbook in mock mode showed that LiteLLM's `/health`
  called both cloud models outside the plugin: no row, no count. It now checks only the local model, with a test that failed
  before the change.
- **The quota counter did not match the plan.** The plan assumed failed attempts count, as OpenRouter's documentation says.
  The number OpenRouter displays moved only on successful answers that were not cache hits. Whether the limit itself uses
  that number is not known.
- **The 2 s failover target does not hold for a refused connection** on this Windows host (`x5a-mock-001`).
- **Memory.** Seven runs stopped below the available-RAM floor and were reported as not completed rather than judged.

## Limits

One process on one machine; limits and breakers reset on restart; no streaming; alerting only while the local monitoring runs, and nothing watches the monitoring itself; small samples; the first cloud
model almost never served. One manual scenario (network adapter off) has not been run. Mock figures show the gateway's
rules, not how a real provider behaves.
