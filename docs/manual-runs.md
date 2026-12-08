# Manual runs: X5c and X6

Two scenarios need a manual step on this machine. The harness does the rest and gives a PASS or FAIL like any other scenario. Both cost 0 upstream quota.

## X6: total outage (Ollama stopped)

TRD §10: X4 plus Ollama stopped; the gateway must answer with a clean JSON error within the worst-case budget (T1 20 s + T2 20 s + T3 60 s = 100 s).

1. Check that available RAM is above the floor (512 MB): Task Manager, Performance, Memory.
2. Quit Ollama: right-click its tray icon, Quit. Then, in PowerShell, `Get-Process ollama*` must list nothing; if it still lists `ollama`, `Stop-Process -Name ollama`.
3. Run the scenario. It refuses to start while anything still answers on T3's address (`http://localhost:11434`):

```powershell
.\.venv\Scripts\python.exe harness\scenarios.py X6
```

4. Start Ollama again (Start menu, or `ollama serve`) and check `ollama list`.

What the checks require: all 5 requests fail with HTTP 502 (or 504) and none is served; the body is the gateway's JSON error (`gateway_unavailable` or `gateway_timeout`); every request ends within 100 s; the first request tried T1, T2 and T3, and the later ones were routed around.

## X5c: internet off, adapter disabled (real path)

TRD §10 X5: T1 and T2 are unreachable, T3 serves. This is the only scenario run on the real path with no network, so it runs in a terminal on the machine itself: anything that needs the internet would drop.

1. In PowerShell, from the repo folder, check the cost line:

```powershell
.\.venv\Scripts\python.exe harness\scenarios.py --list
```

   X5c shows `real, 0 counted upstream call(s)`. With the adapter off nothing leaves the machine, so no quota is used.
2. Disable the network adapter (Settings, Network and Internet, Advanced network settings, Disable). Ollama on `localhost` is not affected.
3. Run the scenario (the flag confirms it uses the real path):

```powershell
.\.venv\Scripts\python.exe harness\scenarios.py X5c --allow-real
```

4. Enable the adapter again. The results are in `results\x5c-real-001\`; `verdict.json` says PASS or FAIL.

What the checks require: all 5 requests are served by T3; the first tried T1, T2 and T3 and recorded its failover time; the later ones were routed around (`breaker_path`); the quota counter did not move (a call with no HTTP response counts 0, A10).

If the command stops with "NOT COMPLETED", read the reason it prints (for example RAM below the floor) and run it again; an aborted run is never judged.
