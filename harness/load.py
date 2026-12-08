r"""Load tests L1 to L3 (TRD 10, Milestone 7), on the same runner as the scenarios: one gateway start and one results folder per run.

  .\.venv\Scripts\python.exe harness\load.py L1     # gateway overhead: instant mock T1, 200 requests, concurrency 4
  .\.venv\Scripts\python.exe harness\load.py L2     # T3 sustained: 30 requests at concurrency 1, then 30 at 2 (needs Ollama)
  .\.venv\Scripts\python.exe harness\load.py L3     # T1 fails 30% of the time: once with fallbacks off, once on

All mock mode, so no quota. L4 (cache across days) is X9 repeated in Milestone 8 and needs no code here. A load test has no
numeric target (NFR-3): its checks say the run was clean and print the measured figures; the report holds the rest.
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Optional

import scenarios as sc
from scenarios import Observed, Phase, Scenario, _check

report = sc.report
WARMUP = 10          # B5: the first requests after a gateway start are slow; they are sent under their own label and discarded
L2_N = 30
L3_N = 200
FLAKY = (("t1", "flaky", 0.3),)  # T1 answers 500 for 30% of requests, seeded (NFR-6); T2 and T3 healthy

LOADS: dict = {s.id: s for s in (
    Scenario("L1", "Gateway overhead: instant mock T1, 200 requests, concurrency 4",
             (Phase("L1-warmup", WARMUP), Phase("L1", 200 - WARMUP, concurrency=4))),
    Scenario("L2", "T3 sustained: 30 requests at concurrency 1, then 30 at 2", (Phase("L2-c1", L2_N), Phase("L2-c2", L2_N, concurrency=2)),
             env={"UPSTREAM_DAILY_CAP": "0"}, t3="ollama"),  # a cap of 0 routes every request straight to T3, which here must be the real model
    Scenario("L3off", "T1 fails 30%, fallbacks off (per-request disable_fallbacks)", (Phase("L3off", L3_N, FLAKY, body={"disable_fallbacks": True}),)),
    Scenario("L3on", "T1 fails 30%, fallbacks on", (Phase("L3on", L3_N, FLAKY),)),
)}


def _figures(values: list) -> str:
    s = report.stats(values)
    if not s["n"]:
        return "no samples"
    p95 = f"p95={s['p95']:g}" if s["p95"] is not None else f"p95 n/a (n<{report.P95_MIN_N}), max={s['max']:g} indicative"
    return f"n={s['n']}  p50={s['p50']:g}  {p95}  max={s['max']:g}"


def _mock_count(o: Observed, tier: str, key: str = "total") -> Optional[int]:
    return None if o.mock is None else o.mock[tier].get(key, 0)  # None makes every comparison fail: no mock stats, no verdict


def check_l1(o: Observed) -> list:
    warm, rows, lines = o.rows["L1-warmup"], o.rows["L1"], o.client["L1"]
    overhead = [l["overhead_ms"] for l in lines if l.get("overhead_ms") is not None]
    clean = all(r["http_status"] == 200 and r["success"] == 1 and r["tier_served"] == "T1" for r in warm + rows)
    return [
        _check("every request answered 200 by T1", warm + rows and clean, f"{len(warm) + len(rows)} rows"),
        _check(f"{WARMUP} warm-up requests discarded, {200 - WARMUP} measured", len(warm) == WARMUP and len(rows) == 200 - WARMUP, f"{len(warm)} and {len(rows)}"),
        _check("every measured response reported its overhead", len(overhead) == len(lines) == 200 - WARMUP, f"{len(overhead)} of {len(lines)}"),
        _check("gateway overhead, ms (client-reported x-litellm-overhead-duration-ms; reported only, NFR-3)", overhead, _figures(overhead)),
        _check("client round trip, ms (reported only)", lines, _figures([l["ms"] for l in lines])),
    ]


def check_l2(o: Observed) -> list:
    out = []
    for label, c in (("L2-c1", 1), ("L2-c2", 2)):
        rows, lines, span = o.rows[label], o.client[label], o.spans_s.get(label)
        ok = len(rows) == L2_N and all(r["http_status"] == 200 and r["success"] == 1 and r["tier_served"] == "T3" and r["route_reason"] == "quota_cap" for r in rows)
        out.append(_check(f"concurrency {c}: {L2_N} requests, all routed straight to T3 (quota_cap) and answered 200", ok, f"{sum(r['success'] for r in rows)} of {len(rows)} succeeded"))
        out.append(_check(f"concurrency {c}: latency ms and throughput (reported only)", lines and span,
                          f"{_figures([l['ms'] for l in lines])}; {len(lines) / span:.3f} requests/s over {span:.1f} s" if span else ""))
    return out


def check_l3off(o: Observed) -> list:
    rows, lines = o.rows["L3off"], o.client["L3off"]
    errors = sum(l["status"] != 200 for l in lines)
    fired, t2 = _mock_count(o, "t1", "500"), _mock_count(o, "t2")
    return [
        _check(f"{L3_N} requests sent", len(lines) == L3_N and len(rows) == L3_N, f"{len(lines)} sent, {len(rows)} rows"),
        _check("T2 was never called (fallbacks are off)", t2 == 0, f"T2 saw {t2}"),
        _check("every T1 fault reached the client as an error", errors == fired, f"{errors} errors, the mock fired {fired}"),
        _check("every other request was served by T1", sum(r["tier_served"] == "T1" and r["success"] == 1 for r in rows) == L3_N - errors, ""),
        _check("error rate with fallbacks off (reported; the configured fault share is 0.3)", True, f"{errors} of {L3_N} = {errors / L3_N:.3f}"),
    ]


def check_l3on(o: Observed) -> list:
    rows = o.rows["L3on"]
    before = sum(r["first_attempt_ok"] == 0 for r in rows)
    fired = _mock_count(o, "t1", "500")
    on_t2 = sum(r["tier_served"] == "T2" for r in rows)
    off = o.notes.get("off_errors")
    return [
        _check(f"all {L3_N} requests answered 200 (error rate after fallback is 0)", len(rows) == L3_N and all(r["http_status"] == 200 and r["success"] == 1 for r in rows), f"{sum(r['success'] for r in rows)} of {len(rows)}"),
        _check("every T1 fault was answered by T2, and T3 was not needed", before == fired == on_t2 and not any(r["tier_served"] == "T3" for r in rows), f"{before} first attempts failed, the mock fired {fired}, T2 served {on_t2}"),
        _check("error rate before fallback equals the fallbacks-off run's error rate (the fault sequence is seeded)", off is not None and before == off,
               f"{before} of {L3_N} = {before / L3_N:.3f} here; the fallbacks-off run ({o.notes.get('off_run')}) had {off}"),
    ]


sc.CHECKS.update({"L1": check_l1, "L2": check_l2, "L3off": check_l3off, "L3on": check_l3on})


def _client_errors(results: Path, run_id: str) -> int:
    lines = (results / run_id / "client.jsonl").read_text(encoding="utf-8").splitlines()
    return sum(json.loads(l)["status"] != 200 for l in lines if l.strip())


def run_l3(min_free_mb: int, results: Path = sc.ROOT / "results") -> int:
    off_id = sc.faults.next_run_id("l3off-mock")
    code = sc.run_scenario(LOADS["L3off"], off_id, min_free_mb, results)
    if code == 2:
        return 2
    on_id = sc.faults.next_run_id("l3on-mock")
    return max(code, sc.run_scenario(LOADS["L3on"], on_id, min_free_mb, results, {"off_errors": _client_errors(results, off_id), "off_run": off_id}))


def main(argv: Optional[list] = None) -> int:
    p = argparse.ArgumentParser(description="Run a load test (TRD 10) in mock mode and write its results folder.")
    p.add_argument("test", choices=("L1", "L2", "L3"))
    p.add_argument("--min-free-mb", type=int, default=sc.faults.MIN_FREE_MB, help="abort when available RAM falls below this (NFR-4)")
    a = p.parse_args(argv)
    if a.test == "L3":
        return run_l3(a.min_free_mb)
    return sc.run_scenario(LOADS[a.test], sc.faults.next_run_id(f"{a.test.lower()}-mock"), a.min_free_mb)


if __name__ == "__main__":
    sys.exit(main())
