r"""Chaos scenarios X1 to X10 (TRD 10, Milestone 7): one command per scenario, one results folder per run.

  .\.venv\Scripts\python.exe harness\scenarios.py --list
  .\.venv\Scripts\python.exe harness\scenarios.py X7                 # mock mode: no quota, a fresh gateway and database
  .\.venv\Scripts\python.exe harness\scenarios.py all-mock           # every mock scenario in turn (about an hour)
  .\.venv\Scripts\python.exe harness\scenarios.py X9 --allow-real    # real mode: spends OpenRouter quota (see --list)

Each run starts its own mock upstream and gateway (so no breaker or counter leaks between runs), sends the scenario's
requests, waits until the log holds one row per request, stops everything, and then judges the rows with the pure checks
below. A check that fails is a finding: it is printed and written to verdict.json, never tuned away. Results go to
results/<run_id>/: run.json (what ran), verdict.json (PASS or FAIL per check), summary.json (the SLO report), client.jsonl
and report.txt (raw, git-ignored). Mock and real results are never mixed.
"""
import argparse
import contextlib
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (ROOT / "scripts", ROOT / "gateway"):
    sys.path.insert(0, str(_p))
import client  # noqa: E402
import faults  # noqa: E402
import report  # noqa: E402
from gateway_core import load_reference_price, utc_now_iso, utc_today  # noqa: E402

HARNESS_VERSION = "m8-1"  # m8-1: real scenarios paced at 6 a minute (C12); m7-1 runs used 8
REFUSED = "http://127.0.0.1:9/v1"    # nothing listens on the discard port: an immediate refusal (X4's closed-port variant, X5a)
BLACKHOLE = "http://192.0.2.1/v1"    # RFC 5737 documentation address: never routed, so a connection just waits (X5b)
REQUEST_TIMEOUT_S = 300.0            # longer than the three upstream timeouts together (20 + 20 + 60 s)
FAILOVER_FAST_MS = 2000              # PRD 5: failover on a fast-fail error takes at most 2 s
REAL_PACE_PER_MIN = 6                # C12: a request can make two Cloudflare entries (T1 then T2), and 6 x 2 stays under C2's 15 per 60 s


# --- The scenarios ---------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Phase:
    label: str                        # the x-scenario tag of every request in the phase, and the key of its rows
    n: int = 0                        # requests to send
    faults: tuple = ()                # (tier, mode, p) set on the mock upstream before the phase starts
    repeat: int = 1                   # X9: the n prompts are sent in round-robin passes, this many passes
    probe_every_s: float = 0.0        # > 0: one request every probe_every_s until T1 answers again, or probe_max_s passes
    probe_max_s: float = 0.0
    concurrency: int = 1              # load tests: requests in flight at once
    body: dict = field(default_factory=dict)  # extra request-body fields (L3 sends disable_fallbacks)
    require_tiers: tuple = ()         # the first request must be answered by one of these tiers, else the run stops; the tier is kept in notes["tier"]


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    phases: tuple
    mode: str = "mock"
    env: dict = field(default_factory=dict)  # overrides on top of the mock defaults (guards off)
    bases: str = "mock"               # where T1 and T2 point: mock | refused | blackhole
    gateway_args: tuple = ()
    max_tokens: int = 32
    real_calls: int = 0               # upstream calls a real run is expected to count against the daily quota
    t3: str = "mock"                  # mock mode: "mock" = a second mock server stands in for Ollama (no 1 GB model in RAM), "ollama" = the real T3
    needs_ollama_down: bool = False   # X6: the user has stopped Ollama; the command refuses to start while T3 still answers


def _t(mode: str, p: Optional[float] = None, tiers: tuple = ("t1", "t2")) -> tuple:
    return tuple((t, mode, p) for t in tiers)


SCENARIOS: dict[str, Scenario] = {s.id: s for s in (
    Scenario("X1", "Wrong API key: 401 on T1 and T2", (Phase("X1", 30, _t("401")),)),
    Scenario("X2", "T1 hangs past its timeout, T2 healthy", (Phase("X2", 20, _t("hang", tiers=("t1",))),)),
    Scenario("X2v", "T1 returns 500, T2 healthy (variant of X2)", (Phase("X2v", 10, _t("500", tiers=("t1",))),)),
    Scenario("X2b", "T1 and T2 both hang", (Phase("X2b", 10, _t("hang")),)),
    Scenario("X3a", "Client rate limit: CLIENT_RPM=5, 12 requests", (Phase("X3a", 12),), env={"CLIENT_RPM": "5"}),
    Scenario("X3b", "Provider 429 on T1 and T2", (Phase("X3b", 12, _t("429")),)),
    Scenario("X4", "Provider outage: 503 on T1 and T2", (Phase("X4", 30, _t("503")),)),
    Scenario("X5a", "Internet off, refused connection", (Phase("X5a", 10),), bases="refused"),
    Scenario("X5b", "Internet off, blackhole", (Phase("X5b", 10),), bases="blackhole"),
    Scenario("X5c", "Internet off, network adapter disabled by hand (real path)", (Phase("X5c", 5),), mode="real", real_calls=0),
    Scenario("X6", "Total outage: 503 on T1 and T2, Ollama stopped by hand", (Phase("X6", 5, _t("503")),), t3="ollama", needs_ollama_down=True),
    Scenario("X7", "Quota guard: UPSTREAM_DAILY_CAP=3, 8 requests", (Phase("X7", 8),), env={"UPSTREAM_DAILY_CAP": "3"}),
    Scenario("X8", "Budget guard: BUDGET_USD_DAILY=0.000001", (Phase("X8", 8),), env={"BUDGET_USD_DAILY": "0.000001"}),
    Scenario("X10", "Recovery: the X4 fault is removed", (
        Phase("X10-outage", 2, _t("503")),
        Phase("X10-recovery", 0, _t("ok"), probe_every_s=5.0, probe_max_s=100.0),
        Phase("X10-after", 2))),
    Scenario("X1r", "Wrong API key, real path (made-up OpenRouter key)", (Phase("X1r", 3),), mode="real",
             gateway_args=("-InvalidProviderKey",), real_calls=0),
    Scenario("X9", "Cache: 10 prompts x 4 sends, real path on T1, else T2", (Phase("X9", 10, repeat=4, require_tiers=("T1", "T2")),), mode="real", real_calls=10),
)}


# --- Checks: pure functions of what was observed -----------------------------------------------------------------------

@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Observed:
    scenario_id: str
    rows: dict                        # phase label -> log rows in time order
    client: dict                      # phase label -> client result lines
    settings: dict                    # effective BREAKER_S and timeouts: .env.example defaults plus the run's overrides
    mock: Optional[dict] = None       # mock upstream request counts at the end (mock runs with a mock T1/T2)
    quota_delta: Optional[int] = None  # upstream calls the gateway counted during the run
    spans_s: dict = field(default_factory=dict)  # phase label -> seconds from first request to last response
    notes: dict = field(default_factory=dict)    # facts the runner measured (X10: recovery_s)


def _ts(row: dict) -> float:
    return datetime.fromisoformat(row["ts_utc"]).timestamp()


def _check(name: str, ok: object, detail: str = "") -> Check:
    return Check(name, bool(ok), detail)


def _served_by(rows: list, tier: str) -> Check:
    bad = [r for r in rows if not (r["http_status"] == 200 and r["success"] == 1 and r["tier_served"] == tier)]
    return _check(f"every request answered 200 by {tier}", rows and not bad, f"{len(rows) - len(bad)} of {len(rows)}")


def _tiers(row: dict) -> list:
    return [a.get("tier") for a in report.attempts_of(row)]


def _breaker_open(row: dict) -> bool:
    return "open" in (row["breaker_state"] or "")


def _mock_reached(o: Observed, t1: int, t2: int) -> list:
    if o.mock is None:
        return []
    got1, got2 = o.mock["t1"]["total"], o.mock["t2"]["total"]
    return [_check(f"the mock upstream saw {t1} request(s) for T1 and {t2} for T2", (got1, got2) == (t1, t2), f"saw T1={got1}, T2={got2}")]


def _breaker_pattern(o: Observed, rows: list, reason: str) -> tuple:
    """First request tries T1 and T2 and falls to T3; later ones are routed around, apart from the probe after each
    BREAKER_S. Returns (checks, number of requests that reached the upstream)."""
    if not rows:
        return [_check("the run has rows", False, "none")], 0
    breaker_s = float(o.settings["BREAKER_S"])
    later = rows[1:]
    routed = [r for r in later if r["routed_around"]]
    probes = [r for r in later if not r["routed_around"]]
    span = _ts(rows[-1]) - _ts(rows[0])
    allowed = int(span // breaker_s) + 1
    checks = [
        _check("first request tried T1 and T2, then fell to T3", _tiers(rows[0]) == ["T1", "T2", "T3"] and not rows[0]["routed_around"],
               f"attempts {_tiers(rows[0])}"),
        _check(f"later requests were routed around ({reason}), at most {allowed} probe(s)",
               all(r["route_reason"] == reason for r in routed) and len(probes) <= allowed,
               f"{len(routed)} routed around, {len(probes)} probe(s) over {span:.0f} s"),
    ]
    return checks, 1 + len(probes)


def check_account_outage(o: Observed) -> list:  # X1, X1r
    rows = o.rows[o.scenario_id]
    checks, reached = _breaker_pattern(o, rows, "breaker_account")
    out = [_served_by(rows, "T3"), *checks, *_mock_reached(o, reached, reached)]
    if o.mock is None and o.quota_delta is not None:
        out.append(_check("a 401 counts nothing against the quota (A10)", o.quota_delta == 0, f"counted {o.quota_delta}"))
    return out


def check_x2(o: Observed) -> list:
    rows = o.rows["X2"]
    limit_ms = float(o.settings["T1_TIMEOUT_S"]) * 1000
    fo = [r["failover_ms"] for r in rows if r["failover_ms"] is not None]
    return [
        _served_by(rows, "T2"),
        _check("T1 was tried first on every request, and no request was routed around", rows and all(_tiers(r) == ["T1", "T2"] and not r["routed_around"] for r in rows), ""),
        _check("no breaker opened", rows and not any(_breaker_open(r) for r in rows), ""),
        _check(f"failover time is about the T1 timeout ({limit_ms:.0f} ms)", rows and len(fo) == len(rows) and all(0.9 * limit_ms <= f <= limit_ms + 5000 for f in fo),
               f"min {min(fo)}, max {max(fo)} ms" if fo else "no failover times"),
        *_mock_reached(o, len(rows), len(rows)),
    ]


def check_x2v(o: Observed) -> list:
    rows = o.rows["X2v"]
    fo = [r["failover_ms"] for r in rows if r["failover_ms"] is not None]
    return [
        _served_by(rows, "T2"),
        _check("no breaker opened and nothing was routed around", rows and not any(_breaker_open(r) or r["routed_around"] for r in rows), ""),
        _check(f"failover on a fast-fail error takes at most {FAILOVER_FAST_MS} ms (PRD 5)", rows and len(fo) == len(rows) and max(fo) <= FAILOVER_FAST_MS,
               f"max {max(fo)} ms" if fo else "no failover times"),
        *_mock_reached(o, len(rows), len(rows)),
    ]


def check_path_outage(o: Observed) -> list:  # X2b, X4, X5a, X5b
    rows = o.rows[o.scenario_id]
    checks, reached = _breaker_pattern(o, rows, "breaker_path")
    out = [_served_by(rows, "T3"), *checks]
    if o.mock is not None:
        out += _mock_reached(o, reached, reached)
    if o.scenario_id in ("X5a", "X5b", "X5c") and o.quota_delta is not None:
        out.append(_check("nothing counted against the quota: a call with no HTTP response counts 0 (A10)", o.quota_delta == 0, f"counted {o.quota_delta}"))
    if o.scenario_id in ("X5a", "X5b", "X5c") and rows:
        out.append(_check("the first request's failover time is recorded", rows[0]["failover_ms"] is not None, f"{rows[0]['failover_ms']} ms (compare X5a with X5b)"))
    if o.scenario_id == "X2b" and rows:
        need = (float(o.settings["T1_TIMEOUT_S"]) + float(o.settings["T2_TIMEOUT_S"])) * 900
        fo = rows[0]["failover_ms"]
        out.append(_check("the first request paid both timeouts", fo is not None and fo >= need, f"failover {fo} ms, both timeouts together are at least {need:.0f} ms"))
    return out


def check_x3a(o: Observed) -> list:
    rows, lines = o.rows["X3a"], o.client["X3a"]
    statuses = [l["status"] for l in lines]
    rejects = [r for r in rows if r["http_status"] == 429]
    return [
        _check("5 requests answered 200, then 7 answered 429", statuses == [200] * 5 + [429] * 7, f"statuses {statuses}"),
        _check("all 12 were sent within 10 s", o.spans_s.get("X3a", 1e9) <= 10, f"{o.spans_s.get('X3a', 0):.1f} s"),
        _check("every 429 carries Retry-After", all((l.get("retry_after_s") or 0) >= 1 for l in lines if l["status"] == 429), ""),
        _check("the 7 rejects are logged as intentional rate_limited", len(rejects) == 7 and all(r["intentional_reject"] == 1 and r["error_class"] == "rate_limited" for r in rejects), f"{len(rejects)} rows"),
        _check("the 5 accepted requests were served by T1", sum(r["tier_served"] == "T1" for r in rows) == 5, ""),
        *_mock_reached(o, 5, 0),
    ]


def check_x3b(o: Observed) -> list:
    rows, lines = o.rows["X3b"], o.client["X3b"]
    checks, reached = _breaker_pattern(o, rows, "breaker_account")
    return [
        _check("the client saw 200 every time", lines and all(l["status"] == 200 for l in lines), f"{sum(l['status'] == 200 for l in lines)} of {len(lines)}"),
        _served_by(rows, "T3"), *checks, *_mock_reached(o, reached, reached),
    ]


def check_x6(o: Observed) -> list:
    rows, lines = o.rows["X6"], o.client["X6"]
    budget_ms = sum(float(o.settings[k]) for k in ("T1_TIMEOUT_S", "T2_TIMEOUT_S", "T3_TIMEOUT_S")) * 1000  # TRD 10: 20 + 20 + 60 s
    pattern, reached = _breaker_pattern(o, rows, "breaker_path")
    slowest = max((r["total_ms"] or 0 for r in rows), default=0)
    return [
        _check("every request failed with HTTP 502 or 504 and none was served", rows and all(r["http_status"] in (502, 504) and r["success"] == 0 and r["tier_served"] is None for r in rows),
               f"statuses {sorted({r['http_status'] for r in rows})}"),
        _check("the client got the clean JSON error (gateway_unavailable or gateway_timeout)", lines and all(l["status"] in (502, 504) and l.get("error_type") in ("gateway_unavailable", "gateway_timeout") for l in lines),
               f"{sorted({str(l.get('error_type')) for l in lines})}"),
        _check(f"every request ended within the worst-case budget ({budget_ms:.0f} ms)", rows and all(r["total_ms"] is not None and r["total_ms"] <= budget_ms for r in rows), f"slowest {slowest} ms"),
        *pattern, *_mock_reached(o, reached, reached),
    ]


def check_x7(o: Observed) -> list:
    rows = o.rows["X7"]
    first, rest = rows[:3], rows[3:]
    return [
        _check("the first 3 requests were served by T1", len(first) == 3 and all(r["tier_served"] == "T1" and r["success"] for r in first), f"{[r['tier_served'] for r in first]}"),
        _check("requests 4 to 8 were routed around (quota_cap) and served by T3", len(rest) == 5 and all(r["routed_around"] and r["route_reason"] == "quota_cap" and r["tier_served"] == "T3" and r["success"] for r in rest), ""),
        *_mock_reached(o, 3, 0),
        _check("the gateway counted 3 upstream calls", o.quota_delta == 3, f"counted {o.quota_delta}"),
    ]


def check_x8(o: Observed) -> list:
    rows = o.rows["X8"]
    k = next((i for i, r in enumerate(rows) if r["routed_around"]), None)
    return [
        _check("the budget tripped within the first 3 requests", k is not None and 1 <= k <= 3, f"first routed-around request: {None if k is None else k + 1}"),
        _check("requests before the trip were served by T1", k is not None and all(r["tier_served"] == "T1" and r["success"] for r in rows[:k]), ""),
        _check("every later request was routed around (budget) and served by T3", k is not None and all(r["routed_around"] and r["route_reason"] == "budget" and r["tier_served"] == "T3" and r["success"] for r in rows[k:]), ""),
        *([_check(f"the mock upstream saw {k} request(s) for T1 and 0 for T2", o.mock["t1"]["total"] == k and o.mock["t2"]["total"] == 0, f"saw {o.mock['t1']['total']} and {o.mock['t2']['total']}")] if o.mock and k is not None else []),
    ]


def check_x9(o: Observed) -> list:
    rows, lines = o.rows["X9"], o.client["X9"]
    groups: dict = {}
    for r in rows:
        groups.setdefault(r["prompt_hash"], []).append(r["cache_status"])
    return [
        _check("10 distinct prompts, 4 sends each", len(groups) == 10 and all(len(g) == 4 for g in groups.values()), f"{len(groups)} prompts, sends {[len(g) for g in groups.values()]}"),
        _check("each prompt: MISS, then HIT, HIT, HIT", groups and all(g == ["MISS", "HIT", "HIT", "HIT"] for g in groups.values()), f"{sum(g == ['MISS', 'HIT', 'HIT', 'HIT'] for g in groups.values())} of {len(groups)} prompts"),
        _check("10 upstream calls in total (a HIT counts 0, A10)", sum(r["upstream_calls"] for r in rows) == 10, f"{sum(r['upstream_calls'] for r in rows)}; the gateway counter moved by {o.quota_delta}"),
        _served_by(rows, o.notes.get("tier") or "T1"),  # the tier that answered the first request (amendment C11)
        _check("the client saw 200 every time", lines and all(l["status"] == 200 for l in lines), ""),
    ]


def check_x10(o: Observed) -> list:
    outage, rec, after = o.rows["X10-outage"], o.rows["X10-recovery"], o.rows["X10-after"]
    every = float(o.notes.get("probe_every_s", 5.0))
    limit = float(o.settings["BREAKER_S"]) + every + 5
    recovery = o.notes.get("recovery_s")
    return [
        _served_by(outage, "T3"),
        _check("the outage opened the path breaker", any(_breaker_open(r) for r in outage), f"breaker {[r['breaker_state'] for r in outage]}"),
        _check(f"T1 served again within {limit:.0f} s of the fault being removed", recovery is not None and recovery <= limit, f"recovery time {recovery} s (BREAKER_S {o.settings['BREAKER_S']}, probes every {every:.0f} s)"),
        _check("until then requests were routed around and served by T3", rec and all(r["routed_around"] and r["tier_served"] == "T3" for r in rec[:-1]), f"{max(len(rec) - 1, 0)} request(s)"),
        _served_by(after, "T1"),
        _check("after recovery nothing is routed around", after and not any(r["routed_around"] for r in after), ""),
        _check("no request failed", all(r["success"] for r in outage + rec + after), ""),
    ]


CHECKS: dict = {
    "X1": check_account_outage, "X1r": check_account_outage, "X2": check_x2, "X2v": check_x2v, "X2b": check_path_outage,
    "X3a": check_x3a, "X3b": check_x3b, "X4": check_path_outage, "X5a": check_path_outage, "X5b": check_path_outage,
    "X5c": check_path_outage, "X6": check_x6, "X7": check_x7, "X8": check_x8, "X9": check_x9, "X10": check_x10,
}


def evaluate(o: Observed) -> list:
    return CHECKS[o.scenario_id](o)


# --- The runner ------------------------------------------------------------------------------------------------------

class RamAbort(Exception):
    """Available RAM fell below the floor (NFR-4); the run is stopped, not judged."""


class PreconditionFailed(Exception):
    """The scenario's starting condition does not hold (for example T1 is rate limited upstream); the run is stopped, not judged."""


def _group(rows: list) -> dict:
    out: dict = {}
    for r in rows:
        out.setdefault(r["scenario"], []).append(r)
    return out


def _run_phases(sc: Scenario, gw: faults.Gateway, mock: Optional[faults.MockUpstream], run_id: str, watch: faults.RamWatch,
                lines: list, spans: dict, notes: dict) -> None:
    prompts, key = client.load_prompts(), client.master_key(sc.mode, run_id)
    pacer = client.Pacer(REAL_PACE_PER_MIN if sc.mode == "real" else None)
    counter = 0
    extra: Optional[dict] = None

    def send(label: str, index: int) -> dict:
        if watch.tripped.is_set():
            raise RamAbort(f"available RAM fell to {watch.min_mb} MB, below the floor of {watch.floor_mb} MB")
        pacer.wait()
        prompt = prompts[index % len(prompts)]
        result = client.send(gw.port, key, prompt, run_id, label, "harness", REQUEST_TIMEOUT_S, max_tokens=sc.max_tokens, extra_body=extra)
        line = {"ts": utc_now_iso(), "mode": sc.mode, "run_id": run_id, "scenario": label, "client_id": "harness", "prompt_id": prompt["id"], **result}
        lines.append(line)
        print(f"  {label:<13} {line['status']!s:>4}  {line.get('tier') or '-':<3}  {line['ms']:>6} ms  {line.get('failover_reason') or ''}", flush=True)
        return line

    for ph in sc.phases:
        for tier, mode, p in ph.faults:
            mock.set_fault(tier, mode, p)
        extra = ph.body or None
        started, first = time.monotonic(), counter
        if ph.probe_every_s:
            notes["probe_every_s"] = ph.probe_every_s
            removed = time.time()
            while time.monotonic() - started < ph.probe_max_s:
                slot = time.monotonic()
                line = send(ph.label, counter)
                counter += 1
                if line.get("tier") == "T1":
                    notes["recovery_s"] = round(time.time() - removed, 1)
                    break
                time.sleep(max(0.0, ph.probe_every_s - (time.monotonic() - slot)))
        elif ph.concurrency > 1:
            with ThreadPoolExecutor(ph.concurrency) as pool:
                list(pool.map(lambda i: send(ph.label, i), range(counter, counter + ph.n)))  # list() re-raises a RamAbort
            counter += ph.n
        else:
            for _ in range(ph.repeat):
                for i in range(ph.n):
                    line = send(ph.label, i if ph.repeat > 1 else counter)
                    if ph.require_tiers and counter == first:
                        if line.get("tier") not in ph.require_tiers:
                            raise PreconditionFailed(f"{ph.label} needs its first request answered by {' or '.join(ph.require_tiers)}, but it was answered by "
                                                     f"{line.get('tier') or 'no tier'} (failover reason {line.get('failover_reason')}); stopped after 1 request")
                        notes["tier"] = line["tier"]
                    counter += 1
        spans[ph.label] = round(time.monotonic() - started, 2)


def run_scenario(sc: Scenario, run_id: str, min_free_mb: int = faults.MIN_FREE_MB, results: Path = ROOT / "results",
                 notes: Optional[dict] = None) -> int:
    """Returns 0 for PASS, 1 for FAIL, 2 when the run could not be completed or judged. `notes` seeds the facts the checks may
    use (L3 passes in the error count of its fallbacks-off run)."""
    out_dir = results / run_id
    out_dir.mkdir(parents=True)  # a results folder is never reused
    machine = faults.describe_machine()  # before anything starts, so "available at start" is true
    watch = faults.RamWatch(min_free_mb).start()
    started = datetime.now(timezone.utc)
    lines: list = []
    spans: dict = {}
    notes = dict(notes or {})
    mock = mock3 = gw = None
    aborted = mock_stats = mock3_stats = None
    quota_before = quota_after = None
    env = {**sc.env}
    try:
        if watch.tripped.is_set():
            raise RamAbort(f"available RAM is {watch.min_mb} MB before the start, below the floor of {min_free_mb} MB")
        print(f"{sc.id}: {sc.title}  run {run_id}  mode {sc.mode}", flush=True)
        if sc.bases == "mock" and sc.mode == "mock":
            mock = faults.MockUpstream(seed=1)
            t1, t2 = mock.base("t1"), mock.base("t2")
        else:
            t1 = t2 = {"refused": REFUSED, "blackhole": BLACKHOLE}.get(sc.bases)
        if sc.mode == "mock" and sc.t3 == "mock":
            mock3 = faults.MockUpstream(seed=2)  # healthy on every request; a scenario that needs T3 down says so with t3="ollama"
            env.update(T3_MODEL="openai/mock-t3", T3_API_BASE=mock3.base("t1"))
        gw = faults.Gateway(sc.mode, run_id, t1, t2, env, sc.gateway_args)
        if sc.mode == "real":
            quota_before = faults.quota_calls(gw.db, utc_today())
        _run_phases(sc, gw, mock, run_id, watch, lines, spans, notes)
        faults.wait_for_rows(gw.db, run_id, len(lines))
        mock_stats = mock.stats() if mock else None
        mock3_stats = mock3.stats() if mock3 else None
        quota_after = faults.quota_calls(gw.db, utc_today() if sc.mode == "real" else None)
    except (RamAbort, PreconditionFailed) as e:
        aborted = str(e)
    except Exception as e:  # the gateway or the mock did not start, or a request helper broke: stop cleanly and say so
        aborted = f"{type(e).__name__}: {e}"
    finally:
        for proc in (gw, mock, mock3):
            if proc is not None:
                proc.stop()
        watch.stop()
    finished = datetime.now(timezone.utc)

    defaults = faults.env_example()
    effective = {**defaults, **(gw.env if gw else env)}
    run = {
        "run_id": run_id, "scenario": sc.id, "title": sc.title, "mode": sc.mode, "harness": HARNESS_VERSION,
        "started_utc": started.isoformat(timespec="seconds"), "finished_utc": finished.isoformat(timespec="seconds"),
        "duration_s": round((finished - started).total_seconds(), 1), "n_sent": len(lines),
        "git": faults.git_state(), "config_hash": faults.config_hash({k: v for k, v in (gw.env if gw else env).items() if k != "T3_API_BASE"}),  # a random port "pinned_models": faults.pinned_models(defaults),
        "env_overrides": gw.env if gw else env, "t1_t2_bases": sc.bases, "gateway_args": list(sc.gateway_args), "max_tokens": sc.max_tokens,
        "phases": [asdict(p) for p in sc.phases], "machine": machine,
        "ram": {"floor_mb": min_free_mb, "min_available_mb": watch.min_mb,
                "peak_used_mb": None if watch.min_mb is None else machine["ram_total_mb"] - watch.min_mb},
        "t3": "mock" if mock3 else "ollama", "mock_requests_seen": mock_stats, "mock_t3_requests_seen": mock3_stats, "aborted": aborted,
    }
    (out_dir / "client.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines), encoding="utf-8")
    if aborted:
        (out_dir / "run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
        print(f"\nNOT COMPLETED: {aborted}\nPartial client lines are in {out_dir / 'client.jsonl'}; no verdict.", flush=True)
        return 2

    rows = report.read_rows(gw.db, run_id)
    observed = Observed(sc.id, _group(rows), {k: [l for l in lines if l["scenario"] == k] for k in {l["scenario"] for l in lines}},
                        effective, mock_stats, None if quota_after is None else quota_after - (quota_before or 0), spans, notes)
    try:
        checks = evaluate(observed)
    except (KeyError, IndexError, TypeError, ValueError) as e:  # missing rows are a failure of the run, not of the harness
        checks = [Check("the run produced the rows the checks need", False, f"{type(e).__name__}: {e}")]
    passed = all(c.ok for c in checks)
    verdict = {"run_id": run_id, "scenario": sc.id, "mode": sc.mode, "n_sent": len(lines), "n_rows": len(rows), "passed": passed,
               "checks": [asdict(c) for c in checks], "measured": notes}
    (out_dir / "run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    (out_dir / "verdict.json").write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        report.main([run_id, "--db", str(gw.db), "--client-log", str(out_dir / "client.jsonl"), "--results-dir", str(results)])
    (out_dir / "report.txt").write_text(buf.getvalue(), encoding="utf-8")
    print(f"\n{sc.id} {'PASS' if passed else 'FAIL'}  (run {run_id}, {sc.mode}, n={len(lines)} sent, {len(rows)} rows, {run['duration_s']} s)")
    for c in checks:
        print(f"  {'PASS' if c.ok else 'FAIL'}  {c.name}" + (f"  [{c.detail}]" if c.detail else ""))
    print(f"  results: {out_dir}")
    return 0 if passed else 1


def main(argv: Optional[list] = None) -> int:
    p = argparse.ArgumentParser(description="Run one chaos scenario (TRD 10) and write its results folder.")
    p.add_argument("scenario", nargs="?", help="a scenario id (see --list) or all-mock")
    p.add_argument("--list", action="store_true", help="show the scenarios and what a real run costs")
    p.add_argument("--run-id", help="default: <scenario>-<mode>-NNN, the next unused number")
    p.add_argument("--allow-real", action="store_true", help="needed for a real-mode scenario: it uses the real path and may spend quota")
    p.add_argument("--min-free-mb", type=int, default=faults.MIN_FREE_MB, help="abort when available RAM falls below this (NFR-4)")
    a = p.parse_args(argv)
    if a.list or not a.scenario:
        for s in SCENARIOS.values():
            cost = f"real, {s.real_calls} counted upstream call(s)" if s.mode == "real" else "mock, no quota" + (", stop Ollama first" if s.needs_ollama_down else "")
            print(f"{s.id:<5} {s.title}  [{cost}]")
        return 0
    ids = [i for i, s in SCENARIOS.items() if s.mode == "mock" and not s.needs_ollama_down] if a.scenario == "all-mock" else [a.scenario]
    if any(i not in SCENARIOS for i in ids) or (a.run_id and len(ids) > 1):
        p.error(f"unknown scenario {a.scenario!r}, or --run-id with more than one scenario")
    if a.run_id and not client.RUN_ID_RE.fullmatch(a.run_id):
        p.error("--run-id must be 1 to 40 letters, digits, '_' or '-'")
    code = 0
    for sid in ids:
        sc = SCENARIOS[sid]
        if sc.mode == "real" and not a.allow_real:
            p.error(f"{sid} uses the real path ({sc.real_calls} counted upstream call(s)); pass --allow-real once you have approved that")
        if sc.needs_ollama_down and not faults.ollama_down():
            p.error(f"{sid} needs Ollama stopped (quit it from the tray and end the ollama process); T3 still answers")
        code = max(code, run_scenario(sc, a.run_id or faults.next_run_id(f"{sid.lower()}-{sc.mode}"), a.min_free_mb))
    return code


if __name__ == "__main__":
    sys.exit(main())
