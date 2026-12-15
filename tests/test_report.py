"""scripts/report.py against a fixture database whose answers were worked out by hand (see the comments)."""
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import gateway_core as gc
import report as rp

SCHEMA = Path(__file__).resolve().parent.parent / "gateway" / "schema.sql"
PRICE = gc.ReferencePrice("test/model", 9e-8, 2.7e-7, "2026-12-07", "fixture")
CALL_USD = 10 * 9e-8 + 20 * 2.7e-7  # 10 prompt and 20 completion tokens = 6.3e-6 dollars
START = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)


def ts(seconds: float) -> str:
    return (START + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def att(tier, outcome, ms, reached=1):
    return {"tier": tier, "outcome": outcome, "ms": ms, "reached_network": reached}


def fixture_rows() -> list[dict]:
    """26 requests in five groups; every expected number in the tests below is computed from this list by hand."""
    rows = []

    def add(**kw):
        i = len(rows)
        base = dict(request_id=f"r{i:02d}", ts_utc=ts(i), mode="mock", run_id="fx", scenario="x9", client_id="c", http_status=200, success=1,
                    intentional_reject=0, error_class=None, attempt_count=1, first_attempt_ok=1, upstream_calls=0, failover_reason=None,
                    routed_around=0, route_reason=None, failover_ms=0, t3_cold=None, cache_status="NA", prompt_tokens=10,
                    completion_tokens=20, cost_actual_usd=0.0, cost_hyp_usd=0.0, quota_used_after=None, prompt_hash=f"u{i}")
        base.update(kw)
        base["serving_attempt_ms"] = kw.get("serving_attempt_ms", kw.get("total_ms"))
        base.setdefault("attempts_json", None)
        rows.append(base)

    used = 0
    for k in range(4):  # group 1: 4 prompts, each sent 3 times on T1: a MISS then 2 HITs (12 rows, scenario x9)
        miss = 200 + 10 * k
        used += 1
        add(tier_served="T1", upstream_model="m1", total_ms=miss, cache_status="MISS", upstream_calls=1, cost_hyp_usd=CALL_USD,
            quota_used_after=used, prompt_hash=f"h{k}", attempts_json=json.dumps([att("T1", "ok", miss)]))
        for hit in (20, 30):
            add(tier_served="T1", upstream_model="m1", total_ms=hit, cache_status="HIT", prompt_hash=f"h{k}",
                attempts_json=json.dumps([att("T1", "ok", hit)]))
    for j in range(1, 7):  # group 2: T1 fails with 500, T2 serves; failover 100..600 ms, serving 150 ms (6 rows, scenario x2)
        used += 1
        add(scenario="x2", tier_served="T2", upstream_model="m2", total_ms=100 * j + 150, serving_attempt_ms=150, failover_ms=100 * j,
            first_attempt_ok=0, attempt_count=2, failover_reason="error_500", upstream_calls=1, cost_hyp_usd=CALL_USD, quota_used_after=used,
            attempts_json=json.dumps([att("T1", "error_500", 100 * j), att("T2", "ok", 150)]))
    for total, reason in ((800, "breaker_path"), (900, "breaker_path"), (1000, "quota_cap"), (1100, "quota_cap")):  # group 3: routed to T3
        add(scenario="x4", tier_served="T3", upstream_model="m3", total_ms=total, first_attempt_ok=None, routed_around=1, route_reason=reason,
            attempts_json=json.dumps([att("T3", "ok", total, 0)]))
    for total in (60000, 61000):  # group 4: everything failed (scenario x6)
        add(scenario="x6", tier_served=None, upstream_model=None, total_ms=total, serving_attempt_ms=None, failover_ms=None, http_status=502,
            success=0, error_class="local", first_attempt_ok=0, attempt_count=3, failover_reason="error_503",
            attempts_json=json.dumps([att("T1", "error_503", 400), att("T2", "error_503", 400), att("T3", "error_timeout", 59000, 0)]))
    for _ in range(2):  # group 5: client rate limit, an intentional reject (scenario x3)
        add(scenario="x3", tier_served=None, upstream_model=None, total_ms=2, serving_attempt_ms=None, failover_ms=None, http_status=429,
            success=0, intentional_reject=1, error_class="rate_limited", first_attempt_ok=None, attempt_count=0, attempts_json="[]")
    return rows


def build_db(path: Path, rows: list[dict]) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    for r in rows:
        cols = ", ".join(r)
        conn.execute(f"INSERT INTO requests ({cols}) VALUES ({', '.join('?' * len(r))})", list(r.values()))
    conn.commit()
    conn.close()
    return path


def client_lines(rows, drop=None, extra=()):
    lines = [{"run_id": "fx", "scenario": r["scenario"], "request_id": r["request_id"], "status": r["http_status"],
              "overhead_ms": 20 + i} for i, r in enumerate(rows) if r["request_id"] != drop]
    lines.append({"run_id": "fx", "scenario": "x9", "request_id": None, "status": 401, "overhead_ms": None})  # the gateway logs no auth failures
    return lines + list(extra)


@pytest.fixture
def summary():
    return rp.summarize(fixture_rows(), PRICE, client_lines(fixture_rows()))


# --- The maths ------------------------------------------------------------------------------------------------

def test_percentile_is_nearest_rank():
    assert rp.percentile([7], 0.5) == 7
    assert rp.percentile(list(range(10, 0, -1)), 0.5) == 5  # 10 values: ceil(5.0) = 5th
    assert rp.percentile(list(range(1, 11)), 0.95) == 10  # ceil(9.5) = 10th
    assert rp.percentile([1, 2, 3, 4], 0.5) == 2


def test_p95_appears_only_from_twenty_samples():
    assert rp.stats(list(range(1, 20)))["p95"] is None  # n = 19: the report shows the max, marked indicative
    assert rp.stats(list(range(1, 21)))["p95"] == 19  # n = 20: ceil(19.0) = 19th
    assert rp.stats([]) == {"n": 0, "p50": None, "p95": None, "max": None}


def test_repeat_flags_start_a_new_window_after_the_cache_ttl():
    rows = [{"ts_utc": ts(s), "prompt_hash": h} for s, h in ((0, "a"), (10, "a"), (20, "b"), (3601, "a"), (3700, "a"), (3650, None), (3651, None))]
    # a: first, repeat, then 3601 s after the first sight the entry has expired, so a new first, then a repeat of that
    assert rp.repeat_flags(rows, 3600) == [False, True, False, False, True, False, False]


# --- Hand-computed fixture ---------------------------------------------------------------------------------------

def test_slo_counts_match_the_hand_computation(summary):
    s = summary
    assert (s["n_requests"], s["mode"], s["run_id"]) == (26, "mock", "fx")
    assert s["slo"]["successes"] == 22 and s["slo"]["intentional_rejects"] == 2
    assert s["slo"]["availability"] == {"value": pytest.approx(22 / 24, abs=1e-6), "n": 24}  # 22 / (26 - 2)
    assert s["slo"]["error_rate_after_fallback"] == {"value": pytest.approx(2 / 24, abs=1e-6), "n": 24}  # (4 failures - 2 rejects) / 24
    assert s["slo"]["error_rate_before_fallback"] == {"value": 0.4, "n": 20}  # 8 of the 20 rows with a first attempt failed
    assert s["tier_mix"] == {"T1": 12, "T2": 6, "T3": 4, "none": 4}
    assert s["error_classes"] == {"local": 2, "rate_limited": 2}
    assert s["failover_reasons"] == {"error_500": 6, "error_503": 2}
    assert s["routed_around"] == {"n": 4, "by_reason": {"breaker_path": 2, "quota_cap": 2}}
    assert s["models_served"] == {"T1": {"m1": 12}, "T2": {"m2": 6}, "T3": {"m3": 4}}


def test_availability_leaves_out_caller_errors():  # amendment M10: TRD 8 availability excludes 400, 413 and 422
    rows = fixture_rows()
    caller = dict(rows[-1], request_id="r99", ts_utc=ts(99), scenario="bad", http_status=400, intentional_reject=0, error_class="caller")
    s = rp.summarize(rows + [caller], PRICE)
    assert s["slo"]["caller_errors"] == 1
    assert s["slo"]["availability"] == {"value": pytest.approx(22 / 24, abs=1e-6), "n": 24}  # unchanged by the caller error
    assert s["slo"]["error_rate_after_fallback"] == {"value": pytest.approx(2 / 24, abs=1e-6), "n": 24}
    assert "caller errors: 1" in rp.render(s)


def test_latency_percentiles_and_the_p95_gate(summary):
    lat = summary["latency_ms"]
    assert lat["served"] == {"n": 22, "p50": 220, "p95": 1000, "max": 1100}  # sorted, 11th = 220, ceil(20.9) = 21st = 1000
    assert lat["by_tier"]["T1"] == {"n": 12, "p50": 30, "p95": None, "max": 230}  # 12 < 20: no p95
    assert lat["by_tier"]["T2"] == {"n": 6, "p50": 450, "p95": None, "max": 750}
    assert lat["by_tier"]["T3"] == {"n": 4, "p50": 900, "p95": None, "max": 1100}
    assert lat["by_cache"]["HIT"] == {"n": 8, "p50": 20, "p95": None, "max": 30}
    assert lat["by_cache"]["MISS"] == {"n": 4, "p50": 210, "p95": None, "max": 230}
    assert "not recorded" in lat["t3_cold_flag"] and lat["t3_warm"] is None


def test_cache_rates(summary):
    c = summary["cache"]
    assert c["status_counts"] == {"HIT": 8, "MISS": 4, "NA": 14}
    assert c["hit_rate"] == {"value": pytest.approx(8 / 12, abs=1e-6), "hits": 8, "n": 12}
    assert c["repeat_hit_rate"]["value"] == 1.0 and (c["repeat_hit_rate"]["hits"], c["repeat_hit_rate"]["n"]) == (8, 8)  # the 4 first sights are out


def test_cost_and_quota_figures(summary):
    cost, quota = summary["cost"], summary["quota"]
    assert cost["actual_usd_per_1000"] == 0
    assert cost["hypothetical_usd_per_1000"] == pytest.approx(10 * CALL_USD / 26 * 1000, abs=1e-6)  # 10 paid-equivalent calls: 0.002423
    assert cost["hypothetical_avoided_by_cache_usd"] == pytest.approx(8 * CALL_USD, abs=1e-9)  # 8 HITs at 6.3e-6
    assert cost["reference_price"]["model"] == "test/model"
    assert (quota["upstream_calls"], quota["quota_used_after_max"]) == (10, 10)
    assert quota["per_100_requests"] == pytest.approx(10 / 26 * 100, abs=1e-4)  # 38.4615


def test_token_totals_show_the_cache_share_and_skip_rows_without_counts():
    rows = fixture_rows()  # every row has 10 prompt and 20 completion tokens; 8 are cache HITs
    rows[-1].update(prompt_tokens=None, completion_tokens=None)
    s = rp.summarize(rows, PRICE)
    assert s["tokens"] == {"n": 25, "prompt": 250, "completion": 500, "from_cache_hits": {"prompt": 80, "completion": 160}}
    assert "Tokens (n=25 rows with counts): prompt 250, completion 500; of which cache HITs 80 and 160" in rp.render(s)


def test_failover_time_counts_only_requests_that_had_a_failed_attempt(summary):
    f = summary["failover"]
    assert (f["requests_with_a_failed_attempt"], f["served_after_failure"], f["not_served"]) == (8, 6, 2)
    assert f["failover_ms_by_scenario"] == {"x2": {"n": 6, "p50": 300, "p95": None, "max": 600}}  # 100..600: ceil(3.0) = 3rd
    assert f["routed_around_not_included"] == 4  # the breaker's quick T3 answers do not dilute it


def test_reconciliation_and_overhead(summary):
    rec = summary["reconciliation"]
    assert (rec["rows"], rec["client_log"], rec["client_lines_without_request_id"]) == (26, 27, 1)
    assert rec["consistent"] and rec["cloudflare_entries_expected"] is None  # mock mode has no Cloudflare
    assert summary["gateway_overhead"]["x9"]["n"] == 12 and summary["gateway_overhead"]["x2"]["p50"] is not None


def test_reconciliation_reports_a_mismatch_instead_of_hiding_it():
    rows = fixture_rows()
    gone = rp.summarize(rows, PRICE, client_lines(rows, drop="r05"))["reconciliation"]
    assert (gone["rows_not_in_client_log"], gone["consistent"]) == (1, False)
    ghost = rp.summarize(rows, PRICE, client_lines(rows, extra=[{"run_id": "fx", "request_id": "never-logged"}]))["reconciliation"]
    assert (ghost["missing_in_database"], ghost["consistent"]) == (["never-logged"], False)
    assert rp.summarize(rows, PRICE)["reconciliation"]["client_log"] is None


def test_real_mode_reports_the_cloudflare_entries_to_expect():
    rows = fixture_rows()
    for r in rows:
        r["mode"] = "real"
    rows[22]["attempts_json"] = json.dumps([att("T1", "error_connect", 4000, 0), att("T2", "error_connect", 4000, 0), att("T3", "ok", 500, 0)])
    # T1/T2 attempts that reached the network: group 1 12, group 2 6 x 2 = 12, group 4 one row x 2 = 2; the refused row adds none = 26
    assert rp.summarize(rows, PRICE)["reconciliation"]["cloudflare_entries_expected"] == 26


def test_render_shows_n_mode_and_the_gate(summary):
    text = rp.render(summary)
    assert "mode=mock" in text and "never the real path" in text
    assert "0.916667  (n=24)" in text and "0.4  (n=20)" in text
    assert "p95 n/a (n<20), max=230 indicative" in text  # T1 has 12 samples
    assert "n=22  p50=220  p95=1,000  max=1,100" in text  # all served has 22 samples, so it has a p95
    assert "policy_errors" in text and "consistent: yes" in text


# --- policy_errors and log_errors (amendment B1) ---------------------------------------------------------------------

def add_counters(db: Path, saved: list[tuple]) -> None:
    conn = sqlite3.connect(db)
    conn.executemany("INSERT INTO counters (run_id, name, value) VALUES (?, ?, ?)", saved)
    conn.commit()
    conn.close()


def test_counters_are_read_for_the_run_only_and_unattributed_ones_are_shown_apart(tmp_path):
    db = build_db(tmp_path / "c.db", fixture_rows())
    add_counters(db, [("fx", "policy_errors", 2), ("fx", "log_errors", 1), ("other", "policy_errors", 5), ("", "log_errors", 3)])
    got = rp.read_counters(db, "fx")
    assert got == {"run": {"policy_errors": 2, "log_errors": 1}, "not_tied_to_a_run": {"policy_errors": 0, "log_errors": 3}}
    text = rp.render(rp.summarize(fixture_rows(), PRICE, None, 3600.0, got))
    assert "policy_errors  2" in text and "log_errors     1" in text
    assert "not tied to a run (whole database): policy_errors=0, log_errors=3" in text


def test_a_run_with_nothing_counted_prints_zeros_and_no_unattributed_line(tmp_path):
    db = build_db(tmp_path / "c.db", fixture_rows())
    text = rp.render(rp.summarize(fixture_rows(), PRICE, None, 3600.0, rp.read_counters(db, "fx")))
    assert "policy_errors  0" in text and "log_errors     0" in text and "not tied to a run" not in text


def test_a_database_without_the_counters_table_says_not_recorded_instead_of_zero(tmp_path):
    db = build_db(tmp_path / "v1.db", fixture_rows())
    conn = sqlite3.connect(db)
    conn.execute("DROP TABLE counters")
    conn.commit()
    conn.close()
    assert rp.read_counters(db, "fx") is None
    s = rp.summarize(fixture_rows(), PRICE, None, 3600.0, None)
    assert s["absorbed_errors"]["recorded"] is False
    assert "policy_errors, log_errors: not recorded (database written before schema version 2" in rp.render(s)


def test_main_puts_the_counters_in_summary_json(tmp_path, capsys):
    db = build_db(tmp_path / "mock-fx.db", fixture_rows())
    add_counters(db, [("fx", "policy_errors", 2)])
    assert rp.main(["fx", "--db", str(db), "--results-dir", str(tmp_path / "results")]) == 0
    assert "policy_errors  2" in capsys.readouterr().out
    written = json.loads((tmp_path / "results" / "fx" / "summary.json").read_text(encoding="utf-8"))
    assert written["absorbed_errors"] == {"recorded": True, "run": {"policy_errors": 2, "log_errors": 0},
                                          "not_tied_to_a_run": {"policy_errors": 0, "log_errors": 0}}


# --- The command ---------------------------------------------------------------------------------------------------

def test_main_writes_summary_json_labelled_mock_and_never_modifies_the_database(tmp_path, capsys):
    db = build_db(tmp_path / "mock-fx.db", fixture_rows())
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    log = tmp_path / "client.jsonl"
    log.write_text("\n".join(json.dumps(l) for l in client_lines(fixture_rows())), encoding="utf-8")
    code = rp.main(["fx", "--db", str(db), "--client-log", str(log), "--results-dir", str(tmp_path / "results")])
    assert code == 0 and "mode=mock" in capsys.readouterr().out
    written = json.loads((tmp_path / "results" / "fx" / "summary.json").read_text(encoding="utf-8"))
    assert written["mode"] == "mock" and written["n_requests"] == 26 and written["reconciliation"]["consistent"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before  # opened read-only
    assert "prompt_hash" not in json.dumps(written)  # aggregates only


def test_main_refuses_empty_runs_mixed_modes_and_bad_ids(tmp_path, capsys):
    rows = fixture_rows()
    db = build_db(tmp_path / "a.db", rows)
    assert rp.main(["nope", "--db", str(db), "--no-write"]) == 2
    assert rp.main(["fx", "--db", str(tmp_path / "missing.db"), "--no-write"]) == 2
    mixed = fixture_rows()
    mixed[0]["mode"] = "real"
    assert rp.main(["fx", "--db", str(build_db(tmp_path / "b.db", mixed)), "--no-write"]) == 2
    assert "more than one mode" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        rp.main(["../escape", "--db", str(db)])
