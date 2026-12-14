r"""Scenario A1 (Milestone 10, docs/monitoring-spec.md section 16): break T1, then T1 and T2, then recover, while the
monitoring watches; measure when each alert fires, reaches Telegram and shows as a pop-up, and when it resolves. Mock only.

  .\scripts\run_monitoring.ps1 -Action start -RunId a1-mock-001 -Timescale demo -DailyCap 100000
  .\.venv\Scripts\python.exe harness\demo_alerts.py --run-id a1-mock-001

Start the monitoring first, with the same run id. This command starts a mock upstream for T1 and T2, a mock T3 and the
gateway (on 127.0.0.1:4000, where the monitoring's probe looks), sends one request every 2 s, changes the faults on a clock,
and at the end silences GatewayDown for its own planned stop. Results: results/<run_id>/ (run.json, verdict.json with the
timeline, summary.json). A check that fails is published as failed, never tuned away.
"""
import argparse
import ctypes
import json
import re
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import scenarios as sc

faults, client, report, Check = sc.faults, sc.client, sc.report, sc.Check
ROOT = sc.ROOT
RUNTIME = ROOT / "monitoring" / "runtime"
PROMETHEUS, ALERTMANAGER, NOTIFIER = "http://127.0.0.1:9090", "http://127.0.0.1:9093", "http://127.0.0.1:9109"
GATEWAY_PORT = 4000
PACE_S = 2.0          # one request every 2 s
IN_FLIGHT = 16        # a hung T1 holds a request 20 s, so about 10 are in flight during that phase
TAIL_S = 45           # after the last alert resolves: Alertmanager sends "resolved" on its next 30 s group interval
HARNESS_VERSION = "a1-1"


@dataclass(frozen=True)
class DemoPhase:
    name: str
    start_s: int
    faults: tuple
    expect: frozenset
    expect_silent: frozenset = frozenset()


PHASES = (
    DemoPhase("healthy", 0, (), frozenset()),
    DemoPhase("t1-hang", 120, (("t1", "hang", None),), frozenset({"LatencyFastBurn", "LatencySlowBurn"}),
              expect_silent=frozenset({"FailoverRateHigh"})),
    DemoPhase("cloud-down", 360, (("t1", "503", None), ("t2", "503", None)),
              frozenset({"CloudTiersDown", "ServingOnlyFromT3", "DegradedSlowBurn"})),
    DemoPhase("recovered", 660, (("t1", "ok", None), ("t2", "ok", None)), frozenset()),
)
END_MAX_S = 1020


# --- Pure parts (tests/test_demo_alerts.py) ----------------------------------------------------------------------

def transitions(polls: list) -> dict:
    """Per alert: the first poll that shows it firing, and the first later poll that does not."""
    out: dict = {}
    for t, firing in polls:
        for name in firing:
            out.setdefault(name, {"fired_s": t, "resolved_s": None})
        for name, seen in out.items():
            if seen["resolved_s"] is None and name not in firing:
                seen["resolved_s"] = t
    return out


def rises(polls: list) -> list:
    """The poll times at which a counter went up."""
    return [t for (_, before), (t, after) in zip(polls, polls[1:]) if after > before]


def popups(log_lines: list, start_utc: datetime) -> list:
    return [{"alertname": l["alertname"], "status": l["status"], "shown": l.get("shown", False),
             "shown_s": round((datetime.fromisoformat(l["shown_utc"]) - start_utc).total_seconds(), 3)} for l in log_lines]


def _window(phases: tuple, i: int) -> tuple:
    return phases[i].start_s, phases[i + 1].start_s if i + 1 < len(phases) else END_MAX_S


def judge(t: dict, phases: tuple, telegram_sent: int, telegram_failed: int, popup_lines: list, mock_counts: dict,
          log_attempts: dict, real_today_before: Optional[int], real_today_after: Optional[int]) -> list:
    notify = set().union(*(p.expect for p in phases))
    silent = set().union(*(p.expect_silent for p in phases))
    expected = notify | silent
    checks = [Check("no alert fired in the healthy phase", not any(v["fired_s"] < phases[1].start_s for v in t.values()),
                    ", ".join(f"{n} at {v['fired_s']} s" for n, v in t.items() if v["fired_s"] < phases[1].start_s))]
    for i, p in enumerate(phases):
        lo, hi = _window(phases, i)
        for name in sorted(p.expect | p.expect_silent):
            fired = t.get(name, {}).get("fired_s")
            checks.append(Check(f"{name} fired in the {p.name} phase ({lo} to {hi} s)", fired is not None and lo <= fired < hi,
                                f"fired at {fired} s" if fired is not None else "never fired"))
    stuck = [n for n, v in t.items() if v["resolved_s"] is None]
    checks.append(Check("every alert that fired was resolved before the end", not stuck, ", ".join(stuck)))
    others = sorted(set(t) - expected)
    checks.append(Check("no other alert fired", not others, ", ".join(others)))
    checks.append(Check(f"Telegram: no failed send, and at least {2 * len(notify)} sends (a firing and a resolved per alert)",
                        telegram_failed == 0 and telegram_sent >= 2 * len(notify), f"{telegram_sent} sent, {telegram_failed} failed"))
    shown = {(l["alertname"], l["status"]) for l in popup_lines if l.get("shown")}
    missing = sorted(f"{n} {s}" for n in notify for s in ("firing", "resolved") if (n, s) not in shown)
    checks.append(Check("a firing and a resolved pop-up shown for every notify alert", not missing, ", ".join(missing)))
    leaked = sorted(n for n in silent if any(l.get("shown") and l["alertname"] == n for l in popup_lines))
    checks.append(Check("silent alerts sent no notification", not leaked, ", ".join(leaked)))
    checks.append(Check("the mock upstream saw exactly the T1 and T2 attempts in the log (no other upstream call)",
                        mock_counts == log_attempts, f"mock {mock_counts}, log {log_attempts}"))
    checks.append(Check("data/real.db's count for today is unchanged", real_today_before == real_today_after,
                        f"before {real_today_before}, after {real_today_after}"))
    return checks


# --- Reading the monitoring -----------------------------------------------------------------------------------------

def _get(url: str, timeout: float = 3.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def firing_demo_alerts() -> frozenset:
    data = json.loads(_get(PROMETHEUS + "/api/v1/alerts"))["data"]["alerts"]
    return frozenset(a["labels"]["alertname"] for a in data if a["state"] == "firing" and a["labels"].get("timescale") == "demo")


def notification_counts(integration: str) -> tuple:
    """(sent, failed) from Alertmanager's own counters, summed over their other labels."""
    text = _get(ALERTMANAGER + "/metrics").decode()
    def total(metric: str) -> float:
        return sum(float(v) for labels, v in re.findall(rf"^{metric}\{{([^}}]*)\}} (\S+)$", text, re.M) if f'integration="{integration}"' in labels)
    return total("alertmanager_notifications_total"), total("alertmanager_notifications_failed_total")


class _MemoryCounters(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


def working_set_mb(pid: int) -> Optional[float]:
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        pmc = _MemoryCounters()
        pmc.cb = ctypes.sizeof(pmc)
        ok = k32.K32GetProcessMemoryInfo(ctypes.c_void_p(handle), ctypes.byref(pmc), pmc.cb)
        return round(pmc.WorkingSetSize / 2**20, 1) if ok else None
    finally:
        k32.CloseHandle(ctypes.c_void_p(handle))


def process_tree(root: int, parents: dict) -> list:
    """root and all its descendants, from a {pid: parent pid} map."""
    out = [root]
    for pid in out:
        out += [child for child, parent in parents.items() if parent == pid and child not in out]
    return out


def monitoring_pids() -> dict:
    """Each monitoring part's process tree (a venv's python.exe starts the real interpreter as a child)."""
    roots = {e["name"]: e["pid"] for e in json.loads((RUNTIME / "pids.json").read_text(encoding="utf-8-sig"))}
    listing = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId | ConvertTo-Json -Compress"],
                             capture_output=True, text=True, timeout=60).stdout
    parents = {p["ProcessId"]: p["ParentProcessId"] for p in json.loads(listing)}
    return {name: process_tree(pid, parents) for name, pid in roots.items()}


def silence_gateway_down(minutes: int = 10) -> None:
    now = datetime.now(timezone.utc)
    body = {"matchers": [{"name": "alertname", "value": "GatewayDown", "isRegex": False},
                         {"name": "timescale", "value": "demo", "isRegex": False}],
            "startsAt": now.isoformat(), "endsAt": (now + timedelta(minutes=minutes)).isoformat(),
            "createdBy": "demo_alerts.py", "comment": "A1 planned stop"}
    req = urllib.request.Request(ALERTMANAGER + "/api/v2/silences", json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=5).read()


# --- The run --------------------------------------------------------------------------------------------------------

class Recorder:
    """Polls the monitoring every second and the memory every 5 s, in a thread, until stopped."""

    def __init__(self, t0: float) -> None:
        self.t0 = t0
        self.alerts: list = []
        self.telegram: list = []
        self.telegram_failed: list = []
        self.webhook: list = []
        self.memory: dict = {}
        self.errors = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def now(self) -> float:
        return round(time.monotonic() - self.t0, 1)

    def _run(self) -> None:
        pids, n = monitoring_pids(), 0
        while not self._stop.is_set():
            t = self.now()
            try:
                self.alerts.append((t, firing_demo_alerts()))
                sent, failed = notification_counts("telegram")
                self.telegram.append((t, sent))
                self.telegram_failed.append((t, failed))
                self.webhook.append((t, notification_counts("webhook")[0]))
            except (OSError, ValueError, KeyError):
                self.errors += 1
            if n % 5 == 0:
                for name, tree in pids.items():
                    sizes = [mb for mb in map(working_set_mb, tree) if mb is not None]
                    if sizes:
                        self.memory.setdefault(name, []).append(round(sum(sizes), 1))
            n += 1
            self._stop.wait(1.0)

    def start(self) -> "Recorder":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(5)


def measure(t: dict, phase_at: dict, rec: Recorder, pops: list) -> dict:
    """Seconds from each fault to the alert firing, Telegram sent and pop-up reported shown, and from the end of that same
    fault (the start of the next phase) to the same three for resolved.
    Telegram sends are not labelled per alert: the time used is the first send at or after the alert changed state."""
    sends = rises(rec.telegram)
    out = {}
    for i, p in enumerate(PHASES):
        for name in sorted(p.expect | p.expect_silent):
            seen = t.get(name)
            if not seen:
                out[name] = {"fired": False}
                continue
            fault, recover = phase_at[p.name], phase_at[PHASES[i + 1].name]  # a fault ends when the next phase begins
            def first(times: list, after: Optional[float]) -> Optional[float]:
                return next((x for x in times if after is not None and x >= after), None)
            def rel(x: Optional[float], base: float) -> Optional[float]:
                return None if x is None else round(x - base, 1)
            pop = lambda status, after: first(sorted(l["shown_s"] for l in pops if l["alertname"] == name and l["status"] == status and l["shown"]), after)
            out[name] = {
                "fault_phase": p.name,
                "fired_after_fault_s": rel(seen["fired_s"], fault),
                "telegram_sent_after_fault_s": rel(first(sends, seen["fired_s"]), fault),
                "popup_after_fault_s": rel(pop("firing", fault), fault),
                "resolved_after_fault_end_s": rel(seen["resolved_s"], recover),
                "telegram_resolved_after_fault_end_s": rel(first(sends, seen["resolved_s"]), recover),
                "popup_resolved_after_fault_end_s": rel(pop("resolved", recover), recover),
            }
    return out


def precheck() -> None:
    groups = [g["name"] for g in json.loads(_get(PROMETHEUS + "/api/v1/rules"))["data"]["groups"]]
    if "gateway-demo" not in groups:
        raise SystemExit(f"The monitoring is not running in the demo time scale (rule groups: {groups}). Start it with -Timescale demo.")
    _get(NOTIFIER + "/health")
    _get(ALERTMANAGER + "/-/ready")


def run(run_id: str, min_free_mb: int, results: Path = ROOT / "results") -> int:
    db = ROOT / "data" / f"mock-{run_id}.db"
    if db.exists() or (results / run_id).exists():
        raise SystemExit(f"{run_id} was used before; pick a new run id (and start the monitoring with it).")
    precheck()
    real_db = ROOT / "data" / "real.db"
    real_before = faults.quota_calls(real_db, report_today()) if real_db.exists() else None
    out_dir = results / run_id
    out_dir.mkdir(parents=True)
    machine = faults.describe_machine()
    watch = faults.RamWatch(min_free_mb).start()
    lines: list = []
    phase_at: dict = {}
    aborted = None
    mock = mock3 = gw = rec = None
    started = datetime.now(timezone.utc)
    try:
        if watch.tripped.is_set():
            raise sc.RamAbort(f"available RAM is {watch.min_mb} MB before the start, below the floor of {min_free_mb} MB")
        mock = faults.MockUpstream(seed=1, hang_s=30.0)
        mock3 = faults.MockUpstream(seed=2)
        gw = faults.Gateway("mock", run_id, mock.base("t1"), mock.base("t2"),
                            {"T3_MODEL": "openai/mock-t3", "T3_API_BASE": mock3.base("t1")}, port=GATEWAY_PORT)
        prompts, key = client.load_prompts(), client.master_key("mock", run_id)
        started = datetime.now(timezone.utc)
        t0 = time.monotonic()
        rec = Recorder(t0).start()
        lock = threading.Lock()

        def send(label: str, index: int) -> None:
            prompt = prompts[index % len(prompts)]
            result = client.send(GATEWAY_PORT, key, prompt, run_id, label, "harness", 300.0, max_tokens=32)
            with lock:
                lines.append({"ts": sc.utc_now_iso(), "mode": "mock", "run_id": run_id, "scenario": label, "client_id": "harness",
                              "prompt_id": prompt["id"], **result})

        with ThreadPoolExecutor(IN_FLIGHT) as pool:
            i, phase, resolved_at = 0, -1, None
            while True:
                elapsed = time.monotonic() - t0
                if watch.tripped.is_set():
                    raise sc.RamAbort(f"available RAM fell to {watch.min_mb} MB, below the floor of {watch.floor_mb} MB")
                while phase + 1 < len(PHASES) and elapsed >= PHASES[phase + 1].start_s:
                    phase += 1
                    for tier, mode, p in PHASES[phase].faults:
                        mock.set_fault(tier, mode, p)
                    phase_at[PHASES[phase].name] = round(time.monotonic() - t0, 1)
                    print(f"  {phase_at[PHASES[phase].name]:>7.1f} s  phase {PHASES[phase].name}", flush=True)
                state = transitions(rec.alerts)
                done = phase == len(PHASES) - 1 and state and all(v["resolved_s"] is not None for v in state.values())
                if done and elapsed >= PHASES[-1].start_s + 60:
                    resolved_at = resolved_at or elapsed
                if elapsed >= END_MAX_S or (resolved_at and elapsed >= resolved_at):
                    break
                pool.submit(send, PHASES[phase].name, i)
                i += 1
                time.sleep(max(0.0, PACE_S - (time.monotonic() - t0 - elapsed)))
        time.sleep(TAIL_S)  # the gateway stays up, without traffic, while the resolved messages go out
        faults.wait_for_rows(gw.db, run_id, len(lines))
    except Exception as e:  # a part that did not start or a request helper that broke: stop cleanly, say so
        aborted = f"{type(e).__name__}: {e}"
    finally:
        if rec is not None:
            rec.stop()
        mock_stats = mock.stats() if mock else None
        try:
            silence_gateway_down()
        except OSError:
            pass
        for proc in (gw, mock, mock3):
            if proc is not None:
                proc.stop()
        watch.stop()
    finished = datetime.now(timezone.utc)
    real_after = faults.quota_calls(real_db, report_today()) if real_db.exists() else None

    pops = popups([json.loads(l) for l in (RUNTIME / "notifier.log").read_text(encoding="utf-8").splitlines() if l.strip()
                   if json.loads(l)["received_utc"] >= started.isoformat(timespec="milliseconds").replace("+00:00", "Z")], started) \
        if (RUNTIME / "notifier.log").exists() else []
    runinfo = {"run_id": run_id, "scenario": "A1", "title": "Monitoring: T1 hangs, then T1 and T2 fail, then recover", "mode": "mock",
               "harness": HARNESS_VERSION, "started_utc": started.isoformat(timespec="seconds"), "finished_utc": finished.isoformat(timespec="seconds"),
               "duration_s": round((finished - started).total_seconds(), 1), "n_sent": len(lines), "git": faults.git_state(),
               "phases": [asdict(p) | {"expect": sorted(p.expect), "expect_silent": sorted(p.expect_silent)} for p in PHASES], "phase_started_s": phase_at, "machine": machine,
               "ram": {"floor_mb": min_free_mb, "min_available_mb": watch.min_mb}, "mock_requests_seen": mock_stats, "aborted": aborted}
    (out_dir / "client.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines), encoding="utf-8")
    (out_dir / "run.json").write_text(json.dumps(runinfo, indent=2) + "\n", encoding="utf-8")
    if aborted:
        print(f"\nNOT COMPLETED: {aborted}", flush=True)
        return 2

    rows = report.read_rows(gw.db, run_id)
    attempts = {"t1": 0, "t2": 0}
    for r in rows:
        for a in report.attempts_of(r):
            if a.get("tier") in ("T1", "T2"):
                attempts[a["tier"].lower()] += 1
    t = transitions(rec.alerts)
    sent = rec.telegram[-1][1] - rec.telegram[0][1] if rec.telegram else 0
    failed = rec.telegram_failed[-1][1] - rec.telegram_failed[0][1] if rec.telegram_failed else 0
    checks = judge(t, PHASES, int(sent), int(failed), pops, {k: mock_stats[k]["total"] for k in ("t1", "t2")}, attempts, real_before, real_after)
    memory = {n: {"peak_mb": max(v), "mean_mb": round(sum(v) / len(v), 1), "samples": len(v)} for n, v in rec.memory.items()}
    measured = {"timeline": t, "intervals": measure(t, phase_at, rec, pops), "telegram_sends": int(sent), "telegram_failed": int(failed),
                "webhook_sends": int(rec.webhook[-1][1] - rec.webhook[0][1]) if rec.webhook else 0, "popups": pops,
                "monitoring_memory": memory, "monitoring_memory_total_peak_mb": round(sum(m["peak_mb"] for m in memory.values()), 1),
                "min_available_ram_mb": watch.min_mb, "poll_errors": rec.errors, "phase_started_s": phase_at,
                "phone_arrival": "not measurable from the laptop: read from the screen recording of the recorded run"}
    passed = all(c.ok for c in checks)
    verdict = {"run_id": run_id, "scenario": "A1", "mode": "mock", "n_sent": len(lines), "n_rows": len(rows), "passed": passed,
               "checks": [asdict(c) for c in checks], "measured": measured}
    (out_dir / "verdict.json").write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")
    report.main([run_id, "--db", str(gw.db), "--client-log", str(out_dir / "client.jsonl"), "--results-dir", str(results)])
    print(f"\nA1 {'PASS' if passed else 'FAIL'}  (run {run_id}, mock, n={len(lines)} sent, {len(rows)} rows)")
    for c in checks:
        print(f"  {'PASS' if c.ok else 'FAIL'}  {c.name}" + (f"  [{c.detail}]" if c.detail else ""))
    print(json.dumps(measured["intervals"], indent=2))
    print(f"monitoring memory, peak MB: {measured['monitoring_memory_total_peak_mb']} ({memory})")
    return 0 if passed else 1


def report_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def main(argv: Optional[list] = None) -> int:
    p = argparse.ArgumentParser(description="Scenario A1: the monitoring's end-to-end demo, mock mode only.")
    p.add_argument("--run-id", required=True)
    p.add_argument("--min-free-mb", type=int, default=faults.MIN_FREE_MB, help="abort when available RAM falls below this (NFR-4)")
    a = p.parse_args(argv)
    if not client.RUN_ID_RE.fullmatch(a.run_id):
        p.error("--run-id must be 1 to 40 letters, digits, '_' or '-'")
    return run(a.run_id, a.min_free_mb)


if __name__ == "__main__":
    sys.exit(main())
