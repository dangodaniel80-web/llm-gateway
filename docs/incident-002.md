# Incident 002: the incident-001 outage, now detected (simulated)

**Simulated, mock.** Run `a1-mock-001`, 2026-12-14, 360 requests (one every 2 s), verdict PASS (12 of 12 checks). A fake
upstream on this machine served T1 and T2, a second one served T3. The monitoring ran in the demo time scale (short windows,
alerts labelled `[DEMO]`). Times are from the run's `verdict.json`, polled every second, so each is good to about 1 s. "Pop-up" means the notifier
reported success (Windows accepted the toast); nobody confirmed seeing each one.

## Summary

T1 hung, then T1 and T2 returned 503, then both recovered. Every request was answered. This time five alerts reached the
phone (Telegram) and the screen (a pop-up), and each sent a "resolved" message.

## Timeline

| Seconds from the run start | Event |
|---|---|
| 0 | Healthy: every request answered by T1. No alert |
| 120.1 | Fault: T1 hangs. The gateway gives up after 20 s and T2 answers |
| 166.7 | `LatencyFastBurn` fires (46.6 s after the fault); Telegram sent at 52.1 s, pop-up reported at 52.3 s |
| 192.6 | `LatencySlowBurn` fires (72.5 s); Telegram 76.8 s, pop-up 77.3 s |
| 360.4 | Fault: T1 and T2 return 503 (the incident-001 outage). The `path` breaker opens; T3 answers |
| 366.7 | `CloudTiersDown` fires (6.3 s after the fault); Telegram 11.7 s, pop-up 12.0 s. `LatencyFastBurn` resolves (6.3 s after the hang ended; Telegram 11.7 s, pop-up 22.0 s) |
| 417.4 | `ServingOnlyFromT3` fires (57.0 s); Telegram 62.3 s, pop-up 61.9 s. `LatencySlowBurn` resolves (57.0 s after the hang ended; Telegram 62.3 s, pop-up 77.0 s) |
| 532.1 | `DegradedSlowBurn` fires (171.7 s); Telegram 177.1 s, pop-up 176.9 s |
| 660.5 | Recovery: both cloud models healthy again |
| 671.9 | `CloudTiersDown` and `ServingOnlyFromT3` resolve (11.4 s after recovery); Telegram 31.8 s; pop-ups 41.8 s and 31.9 s |
| 697.6 | `DegradedSlowBurn` resolves (37.1 s); Telegram 41.4 s, pop-up 56.9 s |

## Impact

None of the 360 requests failed. While T1 hung, answers took about 20 s. During the outage the local model answered.

## Detection

Seconds from the fault to the pop-up reported shown: 12.0 (cloud down) and 52.3 (slow answers). Telegram's send is when
Alertmanager reported success; Telegram does not label sends per alert, so each time is the first send at or after the alert
changed state. Phone arrival: not yet confirmed by the owner. Ten Telegram sends, none
failed; the notifier reported a firing and a resolved pop-up for every expected alert; no other alert fired.

Resolved times count from the end of each alert's own fault. The first version of the driver counted them from the
recovery, which gave negative times for the latency alerts (their fault ended when T1 stopped hanging); the intervals in
`verdict.json` were recomputed from the run's stored data after the fix (its `intervals_note`).

## Cost and footprint

The mock upstream saw exactly the 210 T1 and 125 T2 attempts in the log, so the monitoring made no upstream call;
`data/real.db`'s count for today stayed 0. Peak memory of the monitoring, summed per process tree: 233.6 MB (Prometheus 83.7,
Alertmanager 54.6, exporter 52.3, notifier 43.0), without Grafana. Lowest available RAM in the run: 722 MB (floor 512).

## Lessons

- Breaking T1 alone with a 503 would not alert: T2 answers in milliseconds. A hang is what users feel, and it burned the
  latency budget within a minute.
- The slow-burn degraded alert needed almost three minutes of outage: by design, it is the "this keeps happening" signal.
- `GatewayDown` was silenced for the driver's planned stop at the end.
