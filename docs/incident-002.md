# Incident 002: the incident-001 outage, now detected (simulated)

**Simulated, mock.** Run `a1-mock-003`, 2026-12-14, 360 requests (one every 2 s), verdict PASS (14 of 14 checks). A fake
upstream on this machine served T1 and T2, a second one served T3. The monitoring ran in the demo time scale (short windows,
alerts labelled `[DEMO]`). Times are from the run's `verdict.json`, polled every second, so each is good to about 1 s. "Pop-up" means the notifier
reported success (Windows accepted the toast). Phone arrival confirmed by the owner from a screen recording (Telegram shows
only HH:MM, so phone times have about 60 s precision). An earlier run (`a1-mock-001`, 12 of 12 checks) had the same outcome
but without the silent-alert check and without phone confirmation.

## Summary

T1 hung, then T1 and T2 returned 503, then both recovered. Every request was answered. Six alerts fired: five reached the
phone (Telegram) and the screen (a pop-up) with firing and resolved messages; one (`FailoverRateHigh`, info severity) fired
and resolved silently, with no notification.

## Timeline

| Seconds from the run start | Event |
|---|---|
| 0 | Healthy: every request answered by T1. No alert |
| 120.1 | Fault: T1 hangs. The gateway gives up after 20 s and T2 answers |
| 161.1 | `FailoverRateHigh` fires (41.0 s after the fault). Silent: no Telegram, no pop-up |
| 171.6 | `LatencyFastBurn` fires (51.5 s after the fault); Telegram sent at 56.7 s, pop-up reported at 56.5 s; phone 18:55 |
| 196.5 | `LatencySlowBurn` fires (76.4 s); Telegram 81.6 s, pop-up 81.4 s; phone 18:55 |
| 360.2 | Fault: T1 and T2 return 503 (the incident-001 outage). The `path` breaker opens; T3 answers |
| 365.8 | `CloudTiersDown` fires (5.6 s after the fault); Telegram 10.8 s, pop-up 11.3 s; phone 18:58. `LatencyFastBurn` resolves (5.6 s after the hang ended; Telegram 10.8 s, pop-up 26.3 s; phone 18:58) |
| 401.2 | `FailoverRateHigh` resolves (41.0 s after the hang ended). Silent |
| 416.7 | `ServingOnlyFromT3` fires (56.5 s); Telegram 60.7 s, pop-up 61.3 s; phone 18:59. `LatencySlowBurn` resolves (56.5 s after the hang ended; Telegram 60.7 s, pop-up 81.4 s; phone 18:59) |
| 530.9 | `DegradedSlowBurn` fires (170.7 s); Telegram 175.8 s, pop-up 176.4 s; phone 19:01 |
| 660.3 | Recovery: both cloud models healthy again |
| 676.2 | `CloudTiersDown` and `ServingOnlyFromT3` resolve (15.9 s after recovery); Telegram 31.5 s; pop-ups 41.2 s and 31.2 s; phone 19:04 and 19:03 |
| 696.0 | `DegradedSlowBurn` resolves (35.7 s); Telegram 40.8 s, pop-up 56.2 s; phone 19:04 |

## Phone arrival

Confirmed by the owner from the phone's screen recording of the Telegram chat (`llmgateway_alerts_bot`). Telegram displays
only HH:MM, so each time is good to about 60 s. Every message arrived within the same clock minute as the Telegram send
recorded in `verdict.json`.

| Alert | Status | Phone (HH:MM) | Telegram send after fault (s) |
|---|---|---|---|
| LatencyFastBurn | firing | 18:55 | 56.7 |
| LatencySlowBurn | firing | 18:55 | 81.6 |
| CloudTiersDown | firing | 18:58 | 10.8 |
| LatencyFastBurn | resolved | 18:58 | 10.8 (after hang ended) |
| ServingOnlyFromT3 | firing | 18:59 | 60.7 |
| LatencySlowBurn | resolved | 18:59 | 60.7 (after hang ended) |
| DegradedSlowBurn | firing | 19:01 | 175.8 |
| ServingOnlyFromT3 | resolved | 19:03 | 31.5 (after recovery) |
| CloudTiersDown | resolved | 19:04 | 31.5 (after recovery) |
| DegradedSlowBurn | resolved | 19:04 | 40.8 (after recovery) |

FailoverRateHigh (info, silent) fired at 161.1 s and resolved at 401.2 s with no Telegram and no pop-up, as expected.

## Impact

None of the 360 requests failed. While T1 hung, answers took about 20 s. During the outage the local model answered.

## Detection

Seconds from the fault to the pop-up reported shown: 11.3 (cloud down) and 56.5 (slow answers). Telegram's send is when
Alertmanager reported success; Telegram does not label sends per alert, so each time is the first send at or after the alert
changed state. Phone arrival confirmed from the screen recording: all 10 notifications received. Ten Telegram sends, none
failed; the notifier reported a firing and a resolved pop-up for every notify alert; no other alert fired; the silent alert
sent no notification.

Resolved times count from the end of each alert's own fault. The first version of the driver counted them from the
recovery, which gave negative times for the latency alerts (their fault ended when T1 stopped hanging); the intervals in
`a1-mock-001`'s `verdict.json` were recomputed from the run's stored data after the fix.

## Cost and footprint

The mock upstream saw exactly the 210 T1 and 125 T2 attempts in the log, so the monitoring made no upstream call;
`data/real.db`'s count for today stayed 0. Peak memory of the monitoring, summed per process tree: 230.2 MB (Prometheus 80.9,
Alertmanager 54.4, exporter 52.1, notifier 42.8), without Grafana. Lowest available RAM in the run: 718 MB (floor 512).

## Lessons

- Breaking T1 alone with a 503 would not alert: T2 answers in milliseconds. A hang is what users feel, and it burned the
  latency budget within a minute.
- The slow-burn degraded alert needed almost three minutes of outage: by design, it is the "this keeps happening" signal.
- `FailoverRateHigh` fired silently, 41 s after the hang started — an info-level heads-up that did not page anyone.
- `GatewayDown` was silenced for the driver's planned stop at the end.
