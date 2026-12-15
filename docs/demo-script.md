# Demo script: break T1, get an alert (about 2 minutes of video)

The run itself takes about 11 minutes; record it all, then cut to the moments below. Mock mode: no quota, no cost.

## Before recording

Close heavy apps (the run needs about 1.2 GB free). Grafana is **not** started for the run (it adds 620 MB idle; the dashboard
is shown afterwards). Have the phone with Telegram open beside the screen. Open two PowerShell windows in the repo folder.
Pick a new run id each time (`a1-mock-002`, then `-003`, ...).

## Script

| Video time | Do | Show and say |
|---|---|---|
| 0:00 | Window 1: `.\scripts\run_monitoring.ps1 -Action start -RunId a1-mock-002 -Timescale demo -DailyCap 100000` | Four parts "ready" on 127.0.0.1. "This watches the gateway's log, read-only. It costs no quota." |
| 0:15 | Window 2: `.\.venv\Scripts\python.exe harness\demo_alerts.py --run-id a1-mock-002` | "A fake provider, a gateway, one request every 2 seconds. Everything answered by T1." |
| 0:30 | Cut to run time 2:00, when window 2 prints `phase t1-hang` | "Now the first model hangs. The gateway waits 20 seconds, then the second model answers." |
| 0:45 | Cut to about 2:50 | Pop-up "FIRING: LatencyFastBurn [DEMO]" on screen, the same on the phone. "Users wait; the latency budget burns. My phone knows within a minute." |
| 1:05 | Cut to run time 6:00, `phase cloud-down` | "Now both cloud models fail, the outage from incident 001." |
| 1:15 | Cut to about 6:15 | Pop-up and phone: "FIRING: CloudTiersDown [DEMO]". "The breaker is open; the local model answers, and I know why." |
| 1:30 | Cut to run time 11:00, `phase recovered`, then about 11:15 to 11:45 | "RESOLVED" pop-ups and phone messages. "The cloud is back, and I'm told that too." |
| 1:45 | Window 2 at the end | The PASS lines. "Every alert fired in its phase and resolved; no other alert; no upstream call by the monitoring." |
| 1:55 | Window 1: `.\scripts\run_monitoring.ps1 -Action stop` | "Stop the monitoring; it removes its Telegram files." |

### Grafana dashboard (30 seconds extra)

Start Grafana after the run to show the dashboard without the 620 MB overhead during the alerts.

| Video time | Do | Show and say |
|---|---|---|
| 2:00 | Window 1: `.\scripts\run_monitoring.ps1 -Action start -RunId a1-mock-002 -Timescale demo -DailyCap 100000 -Grafana -NoTelegram` | "Starting the monitoring again, now with Grafana." |
| 2:10 | Open `http://127.0.0.1:3000/d/llm-gateway` in a browser | The dashboard. "The same data, one screen: latency, errors, failovers, tier use." |
| 2:25 | Scroll through the panels | "Nine panels, all from the SQLite log the gateway already writes." |
| 2:30 | Window 1: `.\scripts\run_monitoring.ps1 -Action stop` | Done. |

## After recording

Note the phone's arrival times from the video next to `results/a1-mock-002/verdict.json`; they are the only phone times
there are. Do not commit `data\` or `monitoring\runtime\` (git ignores both).
