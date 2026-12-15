r"""Report for one run (Milestone 6): the SLO tables of TRD section 8 from the SQLite log, and results/<run_id>/summary.json.

Standard library only. It opens the database read-only and reads only aggregates: the log holds a prompt hash, never
prompt text, so summary.json is safe to commit. Every figure carries its n; a p95 is printed only from 20 samples (TRD 8),
and below that the maximum is shown and marked indicative. Percentiles are nearest-rank.

  .\.venv\Scripts\python.exe scripts\report.py <run_id> [--client-log results.jsonl] [--db data\real.db]
"""
import argparse
import json
import math
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "gateway"))
from gateway_core import hyp_cost, load_reference_price  # noqa: E402  (standard-library-only module)

P95_MIN_N = 20  # TRD 8: below this a p95 is just the maximum
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")  # the launcher's rule for a run id
CLOUD = ("T1", "T2")
COUNTERS = ("policy_errors", "log_errors")  # NFR-5; the gateway saves them per run in the counters table (amendment B1)


# --- Small maths ---------------------------------------------------------------------------------------------

def percentile(values: list[float], q: float) -> float:
    """Nearest rank: the smallest sample with at least a fraction q of the samples at or below it."""
    ordered = sorted(values)
    return ordered[max(math.ceil(q * len(ordered)), 1) - 1]


def stats(values: list[float]) -> dict:
    """n, p50, p95 (only from P95_MIN_N samples, else None) and max."""
    if not values:
        return {"n": 0, "p50": None, "p95": None, "max": None}
    return {"n": len(values), "p50": percentile(values, 0.5),
            "p95": percentile(values, 0.95) if len(values) >= P95_MIN_N else None, "max": max(values)}


def ratio(num: float, den: float, places: int = 6) -> Optional[float]:
    return round(num / den, places) if den else None


def token_sum(rows: list[dict]) -> dict:
    return {"prompt": sum(r["prompt_tokens"] for r in rows), "completion": sum(r["completion_tokens"] for r in rows)}


def attempts_of(row: dict) -> list[dict]:
    try:
        parsed = json.loads(row["attempts_json"] or "[]")
    except ValueError:
        return []
    return [a for a in parsed if isinstance(a, dict)] if isinstance(parsed, list) else []


def repeat_flags(rows: list[dict], cache_ttl_s: float) -> list[bool]:
    """True where the row's prompt hash was first seen less than the cache TTL earlier. Rows must be in time order.

    The window starts at the first sight, because the cache entry is stored then (reads do not extend it); a send after
    the window has passed is a new first occurrence.
    """
    window_start: dict[str, float] = {}
    flags = []
    for r in rows:
        t, h = datetime.fromisoformat(r["ts_utc"]).timestamp(), r["prompt_hash"]
        repeat = h is not None and h in window_start and t - window_start[h] <= cache_ttl_s
        if h is not None and not repeat:
            window_start[h] = t
        flags.append(repeat)
    return flags


# --- Reading -------------------------------------------------------------------------------------------------

def read_rows(db: Path, run_id: str) -> list[dict]:
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)  # read-only: the gateway may still be writing
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM requests WHERE run_id = ? ORDER BY ts_utc, rowid", (run_id,))]
    finally:
        conn.close()


def read_counters(db: Path, run_id: str) -> Optional[dict]:
    """The run's policy_errors and log_errors, plus the counts the gateway could not tie to a run. None if the file has no
    counters table (written before schema version 2)."""
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        saved = {(r, n): v for r, n, v in conn.execute("SELECT run_id, name, value FROM counters")}
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    return {"run": {n: saved.get((run_id, n), 0) for n in COUNTERS}, "not_tied_to_a_run": {n: saved.get(("", n), 0) for n in COUNTERS}}


def read_client_log(path: Path, run_id: str) -> list[dict]:
    """The lines of harness/client.py --out that belong to this run."""
    lines = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [l for l in lines if l.get("run_id") == run_id]


# --- The report ----------------------------------------------------------------------------------------------

def summarize(rows: list[dict], price, client_lines: Optional[list[dict]] = None, cache_ttl_s: float = 3600.0,
              counters: Optional[dict] = None) -> dict:
    n = len(rows)
    modes = sorted({r["mode"] for r in rows})
    rejects = sum(r["intentional_reject"] for r in rows)
    successes = sum(r["success"] for r in rows)
    caller = sum(r["error_class"] == "caller" for r in rows)  # amendment M10: a caller's own error (400, 413, 422) is not counted
    effective = n - rejects - caller
    first_attempts = [r["first_attempt_ok"] for r in rows if r["first_attempt_ok"] is not None]
    served = [r for r in rows if r["tier_served"] and r["total_ms"] is not None]
    cacheable = [r for r in served if r["tier_served"] in CLOUD and r["cache_status"] in ("HIT", "MISS")]
    flags = dict(zip((r["request_id"] for r in rows), repeat_flags(rows, cache_ttl_s)))
    repeats = [r for r in cacheable if flags[r["request_id"]]]
    t3 = [r for r in served if r["tier_served"] == "T3"]
    t3_known = [r for r in t3 if r["t3_cold"] is not None]
    failed = [r for r in rows if any(a.get("outcome") != "ok" for a in attempts_of(r))]
    recovered = [r for r in failed if r["tier_served"] and r["failover_ms"] is not None]
    by_scenario: dict[str, list[float]] = defaultdict(list)
    for r in recovered:
        by_scenario[r["scenario"] or "(none)"].append(r["failover_ms"])
    routed = [r for r in rows if r["routed_around"]]
    upstream = sum(r["upstream_calls"] for r in rows)
    used = [r["quota_used_after"] for r in rows if r["quota_used_after"] is not None]
    counted = [r for r in rows if r["prompt_tokens"] is not None and r["completion_tokens"] is not None]
    hits =sum(r["cache_status"] == "HIT" for r in cacheable)
    repeat_hits = sum(r["cache_status"] == "HIT" for r in repeats)
    return {
        "report_version": 1,
        "run_id": rows[0]["run_id"],
        "mode": modes[0] if len(modes) == 1 else modes,
        "n_requests": n,
        "first_ts_utc": rows[0]["ts_utc"],
        "last_ts_utc": rows[-1]["ts_utc"],
        "models_served": {t: dict(Counter(r["upstream_model"] for r in rows if r["tier_served"] == t)) for t in ("T1", "T2", "T3")},
        "slo": {
            "successes": successes,
            "intentional_rejects": rejects,
            "caller_errors": caller,
            "availability": {"value": ratio(successes, effective), "n": effective},
            "error_rate_after_fallback": {"value": ratio(effective - successes, effective), "n": effective},
            "error_rate_before_fallback": {"value": ratio(first_attempts.count(0), len(first_attempts)), "n": len(first_attempts)},
        },
        "tier_mix": dict(Counter(r["tier_served"] or "none" for r in rows)),
        "error_classes": dict(Counter(r["error_class"] for r in rows if r["error_class"])),
        "failover_reasons": dict(Counter(r["failover_reason"] for r in rows if r["failover_reason"])),
        "routed_around": {"n": len(routed), "by_reason": dict(Counter(r["route_reason"] for r in routed))},
        "latency_ms": {
            "served": stats([r["total_ms"] for r in served]),
            "by_tier": {t: stats([r["total_ms"] for r in served if r["tier_served"] == t]) for t in ("T1", "T2", "T3")},
            "by_cache": {c: stats([r["total_ms"] for r in cacheable if r["cache_status"] == c]) for c in ("HIT", "MISS")},
            "t3_cold_flag": "recorded" if t3_known else "not recorded (amendment A7): T3 rows are pooled",
            "t3_warm": stats([r["total_ms"] for r in t3_known if r["t3_cold"] == 0]) if t3_known else None,
            "t3_cold": stats([r["total_ms"] for r in t3_known if r["t3_cold"] == 1]) if t3_known else None,
        },
        "cache": {
            "status_counts": dict(Counter(r["cache_status"] for r in rows)),
            "hit_rate": {"value": ratio(hits, len(cacheable)), "hits": hits, "n": len(cacheable)},
            "repeat_hit_rate": {"value": ratio(repeat_hits, len(repeats)), "hits": repeat_hits, "n": len(repeats), "ttl_s": cache_ttl_s},
        },
        "cost": {
            "n": n,
            "actual_usd_per_1000": ratio(sum(r["cost_actual_usd"] for r in rows) * 1000, n, 6),
            "hypothetical_usd_per_1000": ratio(sum(r["cost_hyp_usd"] for r in rows) * 1000, n, 6),
            "hypothetical_avoided_by_cache_usd": round(sum(hyp_cost(r["prompt_tokens"], r["completion_tokens"], price)
                                                          for r in rows if r["cache_status"] == "HIT"), 9),
            "reference_price": {"model": price.model, "prompt_usd_per_token": price.prompt_usd_per_token,
                                "completion_usd_per_token": price.completion_usd_per_token, "date": price.date},
        },
        # A HIT repeats the cached answer's token counts, so its share is shown apart: the provider did not spend it again.
        "tokens": {"n": len(counted), **token_sum(counted), "from_cache_hits": token_sum([r for r in counted if r["cache_status"] == "HIT"])},
        "failover": {
            "requests_with_a_failed_attempt": len(failed),
            "served_after_failure": len(recovered),
            "not_served": len(failed) - len(recovered),
            "failover_ms_by_scenario": {s: stats(v) for s, v in sorted(by_scenario.items())},
            "routed_around_not_included": len(routed),
        },
        "quota": {"upstream_calls": upstream, "per_100_requests": ratio(upstream * 100, n, 4), "quota_used_after_max": max(used) if used else None},
        "reconciliation": reconcile(rows, client_lines, modes),
        "gateway_overhead": overhead(client_lines),
        "absorbed_errors": {"recorded": True, **counters} if counters else {"recorded": False, "reason": "database written before schema version 2, amendment B1"},
    }


def reconcile(rows: list[dict], client_lines: Optional[list[dict]], modes: list[str]) -> dict:
    """Rows against what the client says it sent (TRD 7); a mismatch is reported, never hidden."""
    cloudflare = sum(1 for r in rows for a in attempts_of(r) if a.get("tier") in CLOUD and a.get("reached_network"))
    out = {"rows": len(rows), "cloudflare_entries_expected": cloudflare if modes == ["real"] else None}
    if client_lines is None:
        return {**out, "client_log": None}
    sent = {l["request_id"] for l in client_lines if l.get("request_id")}
    have = {r["request_id"] for r in rows}
    missing, extra = sorted(sent - have), len(have - sent)
    return {**out, "client_log": len(client_lines), "client_lines_without_request_id": sum(not l.get("request_id") for l in client_lines),
            "missing_in_database": missing[:10], "missing_in_database_count": len(missing), "rows_not_in_client_log": extra,
            "consistent": not missing and not extra}


def overhead(client_lines: Optional[list[dict]]) -> Optional[dict]:
    """Client-reported x-litellm-overhead-duration-ms per scenario. TRD 8 defines the figure for L1 (mock upstream) only."""
    if not client_lines:
        return None
    by_scenario: dict[str, list[float]] = defaultdict(list)
    for l in client_lines:
        if l.get("overhead_ms") is not None:
            by_scenario[l.get("scenario") or "(none)"].append(l["overhead_ms"])
    return {s: stats(v) for s, v in sorted(by_scenario.items())} or None


# --- Output --------------------------------------------------------------------------------------------------

def _num(v: object) -> str:
    return "n/a" if v is None else f"{v:,.6g}" if isinstance(v, float) else f"{v:,}" if isinstance(v, int) else str(v)


def _stats(s: dict) -> str:
    if not s["n"]:
        return "n=0"
    p95 = f"p95={_num(s['p95'])}" if s["p95"] is not None else f"p95 n/a (n<{P95_MIN_N}), max={_num(s['max'])} indicative"
    return f"n={s['n']}  p50={_num(s['p50'])}  {p95}" + (f"  max={_num(s['max'])}" if s["p95"] is not None else "")


def _rate(r: dict) -> str:
    return f"{_num(r['value'])}  ({r['hits']} of {r['n']})" if "hits" in r else f"{_num(r['value'])}  (n={r['n']})"


def render(s: dict) -> str:
    slo, lat, cache, cost, fo, q, rec = s["slo"], s["latency_ms"], s["cache"], s["cost"], s["failover"], s["quota"], s["reconciliation"]
    mode = s["mode"] if isinstance(s["mode"], str) else "+".join(s["mode"])
    out = [f"Run {s['run_id']}  |  mode={mode}  |  n={s['n_requests']}  |  {s['first_ts_utc']} .. {s['last_ts_utc']}"]
    if mode == "mock":
        out.append("Mock upstream: these numbers describe the gateway against a fake upstream, never the real path.")
    out += ["", "SLO (TRD 8)",
            f"  successes                  {slo['successes']} of {s['n_requests']}   (intentional rejects: {slo['intentional_rejects']}, caller errors: {slo['caller_errors']})",
            f"  availability               {_rate(slo['availability'])}",
            f"  error rate after fallback  {_rate(slo['error_rate_after_fallback'])}",
            f"  error rate before fallback {_rate(slo['error_rate_before_fallback'])}   (first attempt failed, requests not routed around)",
            "", "Tier mix            " + ", ".join(f"{t}={c}" for t, c in sorted(s["tier_mix"].items())),
            "Error classes       " + (", ".join(f"{k}={v}" for k, v in sorted(s["error_classes"].items())) or "none"),
            "Failover reasons    " + (", ".join(f"{k}={v}" for k, v in sorted(s["failover_reasons"].items())) or "none"),
            "Routed around       " + f"{s['routed_around']['n']}" + "".join(f"  {k}={v}" for k, v in sorted(s["routed_around"]["by_reason"].items())),
            "", "Latency total_ms (requests that were served; nearest-rank percentiles)", f"  all served    {_stats(lat['served'])}"]
    out += [f"  {t}            {_stats(lat['by_tier'][t])}" for t in ("T1", "T2", "T3")]
    out += [f"  cache {c:<4}    {_stats(lat['by_cache'][c])}" for c in ("HIT", "MISS")]
    out.append(f"  T3 cold flag  {lat['t3_cold_flag']}")
    if lat["t3_warm"] is not None:
        out += [f"  T3 warm       {_stats(lat['t3_warm'])}", f"  T3 cold       {_stats(lat['t3_cold'])}"]
    out += ["", "Cache (T1/T2 requests with a HIT or MISS)",
            f"  hit rate         {_rate(cache['hit_rate'])}",
            f"  repeat hit rate  {_rate(cache['repeat_hit_rate'])}   (first sight of each prompt within {cache['repeat_hit_rate']['ttl_s']:.0f} s excluded)",
            "  status counts    " + ", ".join(f"{k}={v}" for k, v in sorted(cache["status_counts"].items())),
            "", f"Cost per 1,000 requests (n={cost['n']})",
            f"  actual           ${_num(cost['actual_usd_per_1000'])}",
            f"  hypothetical     ${_num(cost['hypothetical_usd_per_1000'])}   (HIT counted at 0)",
            f"  avoided by cache ${_num(cost['hypothetical_avoided_by_cache_usd'])} hypothetical, for the whole run",
            f"  reference price  {cost['reference_price']['model']}, ${cost['reference_price']['prompt_usd_per_token']} per prompt token, "
            f"${cost['reference_price']['completion_usd_per_token']} per completion token, read {cost['reference_price']['date']}",
            "", f"Tokens (n={s['tokens']['n']} rows with counts): prompt {s['tokens']['prompt']:,}, completion {s['tokens']['completion']:,}; "
                f"of which cache HITs {s['tokens']['from_cache_hits']['prompt']:,} and {s['tokens']['from_cache_hits']['completion']:,}",
            "",f"Failover time ms (requests with at least one failed attempt: {fo['requests_with_a_failed_attempt']}; "
                f"served after failure: {fo['served_after_failure']}; not served: {fo['not_served']})"]
    out += [f"  {name:<14} {_stats(v)}" for name, v in fo["failover_ms_by_scenario"].items()] or ["  none"]
    out += [f"  (routed around, reported separately: {fo['routed_around_not_included']})",
            "", f"Quota: {q['upstream_calls']} upstream calls = {_num(q['per_100_requests'])} per 100 requests; highest quota_used_after {_num(q['quota_used_after_max'])}",
            "", "Reconciliation", f"  rows in the database: {rec['rows']}"]
    if rec["client_log"] is None:
        out.append("  client log: not given (--client-log), so rows could not be compared with requests sent")
    else:
        out += [f"  requests sent (client log): {rec['client_log']}  (without a request id: {rec['client_lines_without_request_id']}; "
                f"rows not in the client log: {rec['rows_not_in_client_log']}; sent ids missing from the database: {rec['missing_in_database_count']})",
                f"  consistent: {'yes' if rec['consistent'] else 'NO: see the counts above'}"]
    out.append("  Cloudflare entries expected: " + (_num(rec["cloudflare_entries_expected"]) + " (T1/T2 attempts that reached the network; compare with the dashboard, sampling allowed)"
                                                  if rec["cloudflare_entries_expected"] is not None else "n/a (mock mode)"))
    if s["gateway_overhead"]:
        out += ["", "Gateway overhead ms (client-reported; defined for L1 only, TRD 8)"] + [f"  {k:<14} {_stats(v)}" for k, v in s["gateway_overhead"].items()]
    ab = s["absorbed_errors"]
    out += ["", "Errors the gateway absorbed (NFR-5)"]
    if not ab["recorded"]:
        out.append(f"  policy_errors, log_errors: not recorded ({ab['reason']})")
    else:
        out += [f"  {n:<14} {ab['run'][n]}" for n in COUNTERS]
        if any(ab["not_tied_to_a_run"].values()):
            out.append("  not tied to a run (whole database): " + ", ".join(f"{n}={v}" for n, v in ab["not_tied_to_a_run"].items()))
    return "\n".join(out)


# --- Command line --------------------------------------------------------------------------------------------

def default_db(run_id: str) -> Path:
    mock = ROOT / "data" / f"mock-{run_id}.db"
    return mock if mock.exists() else ROOT / "data" / "real.db"


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="SLO report and summary.json for one run id.")
    p.add_argument("run_id")
    p.add_argument("--db", type=Path, help="default: data/mock-<run_id>.db if it exists, else data/real.db")
    p.add_argument("--client-log", type=Path, help="the --out file of harness/client.py, to reconcile rows with requests sent")
    p.add_argument("--results-dir", type=Path, default=ROOT / "results")
    p.add_argument("--cache-ttl-s", type=float, default=3600.0, help="Cloudflare cache TTL, for the repeat hit rate")
    p.add_argument("--no-write", action="store_true", help="print only; do not write summary.json")
    a = p.parse_args(argv)
    if not RUN_ID_RE.fullmatch(a.run_id):
        p.error("run_id must be 1 to 40 letters, digits, '_' or '-'")
    db = a.db or default_db(a.run_id)
    if not db.is_file():
        print(f"No database at {db}", file=sys.stderr)
        return 2
    rows = read_rows(db, a.run_id)
    if not rows:
        print(f"No rows for run id {a.run_id} in {db.name}", file=sys.stderr)
        return 2
    if len({r["mode"] for r in rows}) > 1:
        print(f"Run id {a.run_id} has rows of more than one mode in {db.name}; a report never mixes mock and real", file=sys.stderr)
        return 2
    summary = summarize(rows, load_reference_price(ROOT / "config" / "reference_price.json"),
                        read_client_log(a.client_log, a.run_id) if a.client_log else None, a.cache_ttl_s, read_counters(db, a.run_id))
    print(render(summary))
    if not a.no_write:
        target = a.results_dir / a.run_id / "summary.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(f"\nWrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
