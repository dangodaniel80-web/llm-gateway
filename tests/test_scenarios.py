"""harness/scenarios.py: the pass/fail checks run on hand-built rows. Each scenario has a run that must PASS and the
mutations that must FAIL, so a check that cannot fail is caught here (a FAIL in a real run is a finding, not noise)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import load as ld  # registers the L1 to L3 checks into sc.CHECKS
import scenarios as sc

ALL = {**sc.SCENARIOS, **ld.LOADS}
START = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)
SETTINGS = {"BREAKER_S": "60", "T1_TIMEOUT_S": "20", "T2_TIMEOUT_S": "20", "T3_TIMEOUT_S": "60"}
CLOSED, PATH_OPEN, ACCOUNT_OPEN = "path=closed,account=closed", "path=open,account=closed", "path=closed,account=open"


def att(*pairs):
    return json.dumps([{"tier": t, "outcome": o, "ms": 10, "reached_network": 1} for t, o in pairs])


def row(i, label, every=2.0, **kw):
    t = START + timedelta(seconds=i * every)
    base = dict(request_id=f"r{i}", ts_utc=t.isoformat(timespec="milliseconds").replace("+00:00", "Z"), scenario=label,
                http_status=200, success=1, intentional_reject=0, error_class=None, tier_served="T3", attempts_json=att(("T3", "ok")),
                routed_around=0, route_reason=None, failover_ms=None, breaker_state=CLOSED, cache_status="NA",
                prompt_hash=f"h{i}", upstream_calls=0)
    return {**base, **kw}


def obs(sid, rows, mock=None, quota=None, client=None, spans=None, notes=None, settings=None):
    by_label: dict = {}
    for r in rows:
        by_label.setdefault(r["scenario"], []).append(r)
    return sc.Observed(sid, by_label, client or {}, settings or SETTINGS, mock, quota, spans or {}, notes or {})


def mock_seen(t1, t2):
    return {"t1": {"total": t1}, "t2": {"total": t2}}


def failed(checks):
    return [c.name for c in checks if not c.ok]


def verdict(o):
    checks = sc.evaluate(o)
    assert checks, "a scenario with no checks can never fail"
    return failed(checks)


# --- Builders of a passing run ---------------------------------------------------------------------------------------

def outage_rows(label, n, reason, state, first_ms=300):
    first = row(0, label, attempts_json=att(("T1", "error_x"), ("T2", "error_x"), ("T3", "ok")), failover_ms=first_ms, breaker_state=state)
    return [first] + [row(i, label, routed_around=1, route_reason=reason, breaker_state=state) for i in range(1, n)]


# --- X1, X1r --------------------------------------------------------------------------------------------------------

def x1(rows=None, mock=mock_seen(1, 1)):
    return obs("X1", rows or outage_rows("X1", 30, "breaker_account", ACCOUNT_OPEN), mock)


def test_x1_passes_when_the_first_request_opens_the_breaker_and_the_rest_are_routed_around():
    assert verdict(x1()) == []


def test_x1_fails_when_nothing_is_routed_around():
    rows = [row(i, "X1", attempts_json=att(("T1", "e"), ("T2", "e"), ("T3", "ok")), failover_ms=300) for i in range(30)]
    assert any("routed around" in n for n in verdict(x1(rows, mock_seen(30, 30))))


def test_x1_fails_on_the_wrong_reason_a_wrong_tier_and_extra_upstream_calls():
    wrong = outage_rows("X1", 30, "breaker_path", ACCOUNT_OPEN)
    assert verdict(x1(wrong)) != []
    t2 = outage_rows("X1", 30, "breaker_account", ACCOUNT_OPEN)
    t2[5]["tier_served"] = "T2"
    assert "every request answered 200 by T3" in verdict(x1(t2))
    assert verdict(x1(mock=mock_seen(30, 30))) != []


def test_x1_fails_when_the_first_request_did_not_try_both_cloud_tiers():
    rows = outage_rows("X1", 30, "breaker_account", ACCOUNT_OPEN)
    rows[0]["attempts_json"] = att(("T1", "e"), ("T3", "ok"))  # T2 skipped
    assert verdict(x1(rows)) == ["first request tried T1 and T2, then fell to T3"]


def test_x1_real_also_requires_the_quota_to_stay_where_it_was():
    o = obs("X1r", outage_rows("X1r", 3, "breaker_account", ACCOUNT_OPEN), None, quota=0)
    assert verdict(o) == []
    o.quota_delta = 2
    assert "a 401 counts nothing against the quota (A10)" in verdict(o)


# --- X2, X2v, X2b ----------------------------------------------------------------------------------------------------

def x2_rows(label, ms, state=CLOSED, n=20):
    return [row(i, label, tier_served="T2", attempts_json=att(("T1", "error_timeout"), ("T2", "ok")), failover_ms=ms, breaker_state=state) for i in range(n)]


def test_x2_passes_when_failover_is_about_the_t1_timeout():
    assert verdict(obs("X2", x2_rows("X2", 20100), mock=mock_seen(20, 20))) == []


@pytest.mark.parametrize("ms, state", [(5000, CLOSED), (20100, PATH_OPEN), (31000, CLOSED)])
def test_x2_fails_on_a_short_failover_an_open_breaker_or_a_long_one(ms, state):
    assert verdict(obs("X2", x2_rows("X2", ms, state), mock=mock_seen(20, 20))) != []


def test_x2v_allows_two_seconds_and_no_more():
    assert verdict(obs("X2v", x2_rows("X2v", 300, n=10), mock=mock_seen(10, 10))) == []
    assert "failover on a fast-fail error takes at most 2000 ms (PRD 5)" in verdict(obs("X2v", x2_rows("X2v", 3000, n=10), mock=mock_seen(10, 10)))


def test_x2b_requires_the_first_request_to_pay_both_timeouts():
    ok = obs("X2b", outage_rows("X2b", 10, "breaker_path", PATH_OPEN, first_ms=40200), mock=mock_seen(1, 1))
    assert verdict(ok) == []
    short = obs("X2b", outage_rows("X2b", 10, "breaker_path", PATH_OPEN, first_ms=20200), mock=mock_seen(1, 1))
    assert "the first request paid both timeouts" in verdict(short)


# --- X3 ------------------------------------------------------------------------------------------------------------

def x3a_parts(extra_ok=0):
    rows = [row(i, "X3a", tier_served="T1", attempts_json=att(("T1", "ok")), upstream_calls=1) for i in range(5)]
    rows += [row(i, "X3a", http_status=429, success=0, intentional_reject=1, error_class="rate_limited", tier_served=None, attempts_json="[]") for i in range(5, 12)]
    lines = [{"status": 200} for _ in range(5 + extra_ok)] + [{"status": 429, "retry_after_s": 12} for _ in range(7 - extra_ok)]
    return rows, lines


def test_x3a_passes_for_five_accepted_and_seven_rejected():
    rows, lines = x3a_parts()
    assert verdict(obs("X3a", rows, mock=mock_seen(5, 0), client={"X3a": lines}, spans={"X3a": 1.5})) == []


def test_x3a_fails_on_a_sixth_acceptance_a_slow_send_and_a_missing_retry_after():
    rows, lines = x3a_parts(extra_ok=1)
    assert verdict(obs("X3a", rows, mock=mock_seen(5, 0), client={"X3a": lines}, spans={"X3a": 1.5})) != []
    rows, lines = x3a_parts()
    assert "all 12 were sent within 10 s" in verdict(obs("X3a", rows, mock=mock_seen(5, 0), client={"X3a": lines}, spans={"X3a": 11}))
    lines[-1] = {"status": 429}
    assert "every 429 carries Retry-After" in verdict(obs("X3a", rows, mock=mock_seen(5, 0), client={"X3a": lines}, spans={"X3a": 1}))


def test_x3b_needs_a_200_for_the_client_and_t3_behind_it():
    rows, lines = outage_rows("X3b", 12, "breaker_account", ACCOUNT_OPEN), [{"status": 200}] * 12
    assert verdict(obs("X3b", rows, mock=mock_seen(1, 1), client={"X3b": lines})) == []
    assert "the client saw 200 every time" in verdict(obs("X3b", rows, mock=mock_seen(1, 1), client={"X3b": lines[:-1] + [{"status": 502}]}))


# --- X4, X5 --------------------------------------------------------------------------------------------------------

def test_x4_passes_and_fails_on_the_breaker_reason_and_the_mock_count():
    assert verdict(obs("X4", outage_rows("X4", 30, "breaker_path", PATH_OPEN), mock=mock_seen(1, 1))) == []
    assert verdict(obs("X4", outage_rows("X4", 30, "breaker_account", PATH_OPEN), mock=mock_seen(1, 1))) != []
    assert verdict(obs("X4", outage_rows("X4", 30, "breaker_path", PATH_OPEN), mock=mock_seen(1, 0))) != []


def test_x5_checks_the_pattern_without_a_mock_and_records_the_first_failover():
    for sid in ("X5a", "X5b", "X5c"):
        checks = sc.evaluate(obs(sid, outage_rows(sid, 10, "breaker_path", PATH_OPEN, first_ms=8000)))
        assert failed(checks) == [] and any(c.name == "the first request's failover time is recorded" for c in checks)


def test_x5_offline_counts_nothing_against_the_quota():
    rows = outage_rows("X5c", 5, "breaker_path", PATH_OPEN, first_ms=8000)
    assert verdict(obs("X5c", rows, quota=0)) == []
    assert verdict(obs("X5c", rows, quota=1)) == ["nothing counted against the quota: a call with no HTTP response counts 0 (A10)"]


def test_a_probe_after_each_breaker_interval_is_allowed_but_not_a_steady_leak():
    rows = outage_rows("X4", 30, "breaker_path", PATH_OPEN)  # 2 s apart: 58 s span, one probe allowed
    rows[10].update(routed_around=0, route_reason=None, attempts_json=att(("T1", "e"), ("T2", "e"), ("T3", "ok")))
    assert verdict(obs("X4", rows, mock=mock_seen(2, 2))) == []
    rows[11].update(routed_around=0, route_reason=None, attempts_json=att(("T1", "e"), ("T2", "e"), ("T3", "ok")))
    assert verdict(obs("X4", rows, mock=mock_seen(3, 3))) != []


# --- X6 ------------------------------------------------------------------------------------------------------------

def x6(n=5, mock=mock_seen(1, 1), **kw):
    row_kw = {"http_status": 502, "success": 0, "tier_served": None, "breaker_state": PATH_OPEN, "total_ms": 900, **kw.pop("row", {})}
    first = row(0, "X6", attempts_json=att(("T1", "error_503"), ("T2", "error_503"), ("T3", "error_connect")), **row_kw)
    rest = [row(i, "X6", routed_around=1, route_reason=kw.pop("reason", "breaker_path") if i == 1 else "breaker_path", attempts_json=att(("T3", "error_connect")), **row_kw) for i in range(1, n)]
    lines = [{"status": 502, "error_type": "gateway_unavailable", "ms": 50}] * n if "lines" not in kw else kw["lines"]
    return obs("X6", [first] + rest, mock, client={"X6": lines})


def test_x6_passes_when_every_request_gets_the_clean_error_within_the_budget():
    assert verdict(x6()) == []
    assert verdict(obs("X6", x6().rows["X6"], mock_seen(1, 1), client={"X6": [{"status": 504, "error_type": "gateway_timeout", "ms": 90000}] * 5})) == []  # 504 is the other allowed code


def test_x6_fails_on_a_served_request_a_wrong_body_a_slow_one_or_a_missing_time():
    assert verdict(x6(row={"success": 1, "tier_served": "T3", "http_status": 200})) == ["every request failed with HTTP 502 or 504 and none was served"]
    assert verdict(x6(lines=[{"status": 502, "error_type": None, "ms": 5}] * 5)) == ["the client got the clean JSON error (gateway_unavailable or gateway_timeout)"]
    assert verdict(x6(row={"total_ms": 100001})) == ["every request ended within the worst-case budget (100000 ms)"]
    assert verdict(x6(row={"total_ms": None})) == ["every request ended within the worst-case budget (100000 ms)"]


def test_x6_also_checks_the_breaker_pattern_and_the_mock_count():
    assert any(n.startswith("later requests were routed around") for n in verdict(x6(reason="breaker_account")))
    assert verdict(x6(mock=mock_seen(5, 5))) == ["the mock upstream saw 1 request(s) for T1 and 1 for T2"]


def test_x6_refuses_to_start_while_ollama_answers_and_is_left_out_of_all_mock(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(sc, "run_scenario", lambda scn, *a, **k: ran.append(scn.id) or 0)
    monkeypatch.setattr(sc.faults, "ollama_down", lambda base=None: False)
    with pytest.raises(SystemExit):
        sc.main(["X6"])
    assert "needs Ollama stopped" in capsys.readouterr().err and ran == []
    monkeypatch.setattr(sc.faults, "ollama_down", lambda base=None: True)
    assert sc.main(["X6"]) == 0 and ran == ["X6"]
    ran.clear()
    sc.main(["all-mock"])
    assert "X6" not in ran and "X7" in ran


# --- X7, X8 --------------------------------------------------------------------------------------------------------

def x7_rows():
    return [row(i, "X7", tier_served="T1", attempts_json=att(("T1", "ok")), upstream_calls=1) for i in range(3)] + \
           [row(i, "X7", routed_around=1, route_reason="quota_cap") for i in range(3, 8)]


def test_x7_passes_and_fails_when_a_fourth_call_reaches_the_upstream():
    assert verdict(obs("X7", x7_rows(), mock=mock_seen(3, 0), quota=3)) == []
    assert verdict(obs("X7", x7_rows(), mock=mock_seen(4, 0), quota=3)) != []
    assert "the gateway counted 3 upstream calls" in verdict(obs("X7", x7_rows(), mock=mock_seen(3, 0), quota=4))


def x8_rows(k):
    return [row(i, "X8", tier_served="T1", attempts_json=att(("T1", "ok"))) for i in range(k)] + \
           [row(i, "X8", routed_around=1, route_reason="budget") for i in range(k, 8)]


def test_x8_requires_the_budget_to_trip_early_and_hold():
    assert verdict(obs("X8", x8_rows(1), mock=mock_seen(1, 0))) == []
    assert verdict(obs("X8", x8_rows(8), mock=mock_seen(8, 0))) != []  # never tripped
    assert verdict(obs("X8", x8_rows(5), mock=mock_seen(5, 0))) != []  # tripped too late
    late = x8_rows(1)
    late[6]["routed_around"], late[6]["route_reason"] = 0, None
    assert verdict(obs("X8", late, mock=mock_seen(1, 0))) != []
    other = x8_rows(1)
    other[6]["route_reason"] = "quota_cap"  # routed around, but not by the budget
    assert verdict(obs("X8", other, mock=mock_seen(1, 0))) == ["every later request was routed around (budget) and served by T3"]


# --- X9 ------------------------------------------------------------------------------------------------------------

def x9_rows(statuses=("MISS", "HIT", "HIT", "HIT"), tier="T1"):
    rows, i = [], 0
    for _ in range(4):  # round-robin passes: pass 0 is the MISS, the others HIT
        for p in range(10):
            status = statuses[_]
            rows.append(row(i, "X9", prompt_hash=f"p{p}", tier_served=tier, cache_status=status, upstream_calls=int(status == "MISS")))
            i += 1
    return rows


def test_x9_passes_for_miss_then_three_hits_and_ten_upstream_calls():
    assert verdict(obs("X9", x9_rows(), quota=10, client={"X9": [{"status": 200}] * 40})) == []


def test_x9_judges_the_tier_that_answered_the_first_request():
    ok = {"X9": [{"status": 200}] * 40}
    assert verdict(obs("X9", x9_rows(tier="T2"), quota=10, client=ok, notes={"tier": "T2"})) == []
    assert verdict(obs("X9", x9_rows(tier="T1"), quota=10, client=ok, notes={"tier": "T2"})) == ["every request answered 200 by T2"]
    mixed = x9_rows(tier="T2")
    mixed[7]["tier_served"] = "T3"
    assert verdict(obs("X9", mixed, quota=10, client=ok, notes={"tier": "T2"})) == ["every request answered 200 by T2"]


def test_x9_fails_when_a_hit_is_a_miss_or_the_upstream_was_called_too_often():
    rows = x9_rows(("MISS", "MISS", "HIT", "HIT"))
    for r in rows[10:20]:
        r["upstream_calls"] = 0  # the call count alone looks right (10), so only the MISS/HIT pattern can catch this
    assert verdict(obs("X9", rows, quota=10, client={"X9": [{"status": 200}] * 40})) == ["each prompt: MISS, then HIT, HIT, HIT"]
    rows = x9_rows()
    rows[12]["upstream_calls"] = 1
    assert any("upstream calls" in n for n in verdict(obs("X9", rows, quota=11, client={"X9": [{"status": 200}] * 40})))


# --- X10 -----------------------------------------------------------------------------------------------------------

def x10(recovery=62.5):
    outage = outage_rows("X10-outage", 2, "breaker_path", PATH_OPEN)
    rec = [row(i, "X10-recovery", routed_around=1, route_reason="breaker_path", breaker_state=PATH_OPEN) for i in range(5)]
    rec.append(row(5, "X10-recovery", tier_served="T1", attempts_json=att(("T1", "ok"))))
    after = [row(i, "X10-after", tier_served="T1", attempts_json=att(("T1", "ok"))) for i in range(2)]
    return obs("X10", outage + rec + after, notes={"recovery_s": recovery, "probe_every_s": 5.0})


def test_x10_passes_when_t1_returns_within_the_breaker_time_plus_a_probe_interval():
    assert verdict(x10()) == []


def test_x10_fails_without_recovery_or_after_a_late_one():
    assert "T1 served again within 70 s of the fault being removed" in verdict(x10(recovery=None))
    assert "T1 served again within 70 s of the fault being removed" in verdict(x10(recovery=90))


# --- A phase that needs a healthy tier ---------------------------------------------------------------------------------

def test_a_phase_that_needs_an_answering_tier_stops_after_one_request_and_otherwise_runs_on(monkeypatch):
    import threading
    import types
    sent = []
    answer = {"tier": "T3", "failover_reason": "error_timeout"}
    monkeypatch.setattr(sc.client, "send", lambda *a, **k: sent.append(1) or {"status": 200, "ms": 5, **answer})
    scn = sc.Scenario("Z", "t", (sc.Phase("Z", 5, repeat=2, require_tiers=("T1", "T2")),))
    watch = types.SimpleNamespace(tripped=threading.Event(), min_mb=None, floor_mb=512)
    lines = []
    with pytest.raises(sc.PreconditionFailed, match="T1 or T2.*answered by T3.*error_timeout"):
        sc._run_phases(scn, types.SimpleNamespace(port=1), None, "r1", watch, lines, {}, {})
    assert len(sent) == 1 and len(lines) == 1
    for tier in ("T1", "T2"):  # either cloud tier lets the run go on, and the tier is saved for the checks
        answer.update(tier=tier, failover_reason="error_429" if tier == "T2" else None)
        lines.clear()
        notes = {}
        sc._run_phases(scn, types.SimpleNamespace(port=1), None, "r1", watch, lines, {}, notes)
        assert len(lines) == 10 and notes["tier"] == tier
    assert sc.SCENARIOS["X9"].phases[0].require_tiers == ("T1", "T2")


# --- Missing data is a failure, not a crash ---------------------------------------------------------------------------

@pytest.mark.parametrize("sid", sorted(sc.CHECKS))
def test_a_scenario_with_no_rows_fails_instead_of_raising(sid):
    labels = [p.label for p in ALL[sid].phases]
    o = sc.Observed(sid, {l: [] for l in labels}, {l: [] for l in labels}, SETTINGS)
    assert sc.evaluate(o) and failed(sc.evaluate(o))


# --- The scenario table and the command ------------------------------------------------------------------------------

def test_every_scenario_has_checks_and_a_real_one_says_what_it_costs():
    assert set(ALL) == set(sc.CHECKS)
    assert {s.id for s in sc.SCENARIOS.values() if s.mode == "real"} == {"X1r", "X5c", "X9"}
    assert sc.SCENARIOS["X9"].real_calls == 10 and sc.SCENARIOS["X1r"].gateway_args == ("-InvalidProviderKey",)


def test_only_x6_and_l2_need_the_real_t3_the_other_mock_scenarios_use_a_stand_in():
    real_t3 = {i for i, x in ALL.items() if x.mode == "mock" and x.t3 == "ollama"}
    assert real_t3 == {"X6", "L2"}
    assert {x.t3 for i, x in ALL.items() if i not in real_t3} <= {"mock", "ollama"} and ALL["X4"].t3 == "mock"


def test_run_ids_built_from_a_scenario_id_fit_the_launchers_rule():
    import client
    for s in sc.SCENARIOS.values():
        assert client.RUN_ID_RE.fullmatch(f"{s.id.lower()}-{s.mode}-001")


def test_a_real_scenario_needs_allow_real_and_an_unknown_one_is_refused(capsys):
    with pytest.raises(SystemExit):
        sc.main(["X9"])
    assert "--allow-real" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        sc.main(["X99"])
    assert sc.main(["--list"]) == 0 and "X9" in capsys.readouterr().out


# --- L1 to L3 (harness/load.py) ----------------------------------------------------------------------------------------

def t1_row(i, label, **kw):
    return row(i, label, **{"tier_served": "T1", "attempts_json": att(("T1", "ok")), "first_attempt_ok": 1, **kw})


def check(o, prefix):
    return next(c for c in sc.evaluate(o) if c.name.startswith(prefix))


def l1(lines=None, warm=10, n=190, **row_kw):
    lines = [{"status": 200, "ms": 20 + i, "overhead_ms": 3 + i % 4} for i in range(n)] if lines is None else lines
    rows = [t1_row(i, "L1-warmup") for i in range(warm)] + [t1_row(i, "L1", **row_kw) for i in range(n)]
    return obs("L1", rows, client={"L1-warmup": [], "L1": lines})


def test_l1_passes_and_reports_overhead_without_judging_it():
    o = l1()
    assert verdict(o) == []
    detail = check(o, "gateway overhead").detail
    assert "n=190" in detail and "p95=" in detail and "n/a" not in detail  # n >= 20, so a p95 is allowed


def test_l1_fails_on_a_wrong_warmup_count_a_non_t1_answer_an_error_and_a_missing_overhead():
    assert verdict(l1(warm=9)) == [f"{ld.WARMUP} warm-up requests discarded, {200 - ld.WARMUP} measured"]
    assert "every request answered 200 by T1" in verdict(l1(tier_served="T3"))
    assert "every request answered 200 by T1" in verdict(l1(http_status=500, success=0))
    lines = [{"status": 200, "ms": 20, "overhead_ms": None}] + [{"status": 200, "ms": 20, "overhead_ms": 4}] * 189
    assert verdict(l1(lines)) == ["every measured response reported its overhead"]


def test_figures_say_when_a_p95_is_not_allowed():
    assert "p95 n/a" in ld._figures([1, 2, 3]) and ld._figures([]) == "no samples"


def l2(c1=30, c2=30, reason="quota_cap", spans=None):
    rows = lambda label, n: [row(i, label, routed_around=1, route_reason=reason) for i in range(n)]
    lines = lambda n: [{"status": 200, "ms": 400} for _ in range(n)]
    return obs("L2", rows("L2-c1", c1) + rows("L2-c2", c2), client={"L2-c1": lines(c1), "L2-c2": lines(c2)},
               spans={"L2-c1": 12.0, "L2-c2": 8.0} if spans is None else spans)


def test_l2_passes_and_reports_throughput():
    o = l2()
    assert verdict(o) == []
    assert "2.500 requests/s" in check(o, "concurrency 1: latency").detail and "3.750 requests/s" in check(o, "concurrency 2: latency").detail


def test_l2_fails_on_a_short_run_a_wrong_route_and_a_missing_timing():
    assert len(verdict(l2(c2=29))) == 1 and verdict(l2(c2=29))[0].startswith("concurrency 2: 30 requests")
    assert len(verdict(l2(reason="breaker_path"))) == 2  # both phases
    assert len(verdict(l2(spans={}))) == 2


def l3off(errors=60, fired=None, t2=0, n=200, served="T1"):
    ok = [t1_row(i, "L3off", tier_served=served) for i in range(n - errors)]
    bad = [row(i, "L3off", http_status=500, success=0, tier_served=None, attempts_json=att(("T1", "error_500")), first_attempt_ok=0) for i in range(errors)]
    lines = [{"status": 200, "ms": 20}] * (n - errors) + [{"status": 500, "ms": 20}] * errors
    return obs("L3off", ok + bad, mock={"t1": {"total": n, "500": errors if fired is None else fired}, "t2": {"total": t2}}, client={"L3off": lines})


def test_l3off_passes_and_reports_the_error_rate():
    o = l3off()
    assert verdict(o) == []
    assert "60 of 200 = 0.300" in check(o, "error rate").detail


def test_l3off_fails_when_t2_is_called_a_fault_is_absorbed_or_a_request_is_missing():
    assert verdict(l3off(t2=1)) == ["T2 was never called (fallbacks are off)"]
    assert verdict(l3off(fired=61)) == ["every T1 fault reached the client as an error"]
    assert "200 requests sent" in verdict(l3off(n=199))
    assert verdict(l3off(served="T3")) == ["every other request was served by T1"]


def l3on(before=60, fired=None, off=60, n=200, t3=0, failed_requests=0):
    ok = [t1_row(i, "L3on") for i in range(n - before)]
    fell = [row(i, "L3on", tier_served="T2", first_attempt_ok=0, attempts_json=att(("T1", "error_500"), ("T2", "ok"))) for i in range(before - t3)]
    fell += [row(i, "L3on", tier_served="T3", first_attempt_ok=0, attempts_json=att(("T1", "error_500"), ("T2", "error_500"), ("T3", "ok"))) for i in range(t3)]
    rows = ok + fell
    for r in rows[:failed_requests]:
        r.update(http_status=502, success=0)
    return obs("L3on", rows, mock={"t1": {"total": n, "500": before if fired is None else fired}, "t2": {"total": before}},
               notes={"off_errors": off, "off_run": "l3off-mock-001"} if off is not None else {})


def test_l3on_passes_when_every_fault_is_answered_by_t2_and_matches_the_off_run():
    o = l3on()
    assert verdict(o) == []
    assert "l3off-mock-001" in check(o, "error rate before fallback").detail


def test_l3on_fails_on_an_error_a_t3_answer_a_fault_count_mismatch_or_no_off_run():
    assert verdict(l3on(failed_requests=1))[0].startswith("all 200 requests answered 200")
    assert verdict(l3on(t3=2)) == ["every T1 fault was answered by T2, and T3 was not needed"]
    assert verdict(l3on(fired=59)) == ["every T1 fault was answered by T2, and T3 was not needed"]
    differs = verdict(l3on(off=59))
    assert differs == ["error rate before fallback equals the fallbacks-off run's error rate (the fault sequence is seeded)"]
    assert verdict(l3on(off=None)) == differs


def test_the_load_specs_send_what_the_checks_expect():
    assert ld.LOADS["L3off"].phases[0].body == {"disable_fallbacks": True} and ld.LOADS["L3on"].phases[0].body == {}
    assert ld.LOADS["L3off"].phases[0].faults == ld.LOADS["L3on"].phases[0].faults == (("t1", "flaky", 0.3),)  # same seeded sequence
    assert ld.LOADS["L2"].env == {"UPSTREAM_DAILY_CAP": "0"} and all(l.mode == "mock" for l in ld.LOADS.values())
    assert sum(p.n for p in ld.LOADS["L1"].phases) == 200 and ld.LOADS["L1"].phases[0].label == "L1-warmup"


def test_client_errors_counts_every_non_200_including_a_transport_failure(tmp_path):
    (tmp_path / "r1").mkdir()
    (tmp_path / "r1" / "client.jsonl").write_text('{"status": 200}\n{"status": 500}\n{"status": null}\n\n', encoding="utf-8")
    assert ld._client_errors(tmp_path, "r1") == 2


def test_l3_hands_the_off_runs_error_count_to_the_on_run_and_skips_it_after_an_abort(monkeypatch, tmp_path):
    calls = []

    def fake(scn, run_id, min_free, results, notes=None, code=0):
        calls.append((scn.id, run_id, notes))
        (results / run_id).mkdir(parents=True)
        (results / run_id / "client.jsonl").write_text('{"status": 500}\n{"status": 200}\n{"status": 500}\n', encoding="utf-8")
        return code

    monkeypatch.setattr(sc, "run_scenario", fake)
    monkeypatch.setattr(sc.faults, "next_run_id", lambda prefix, root=None: f"{prefix}-001")
    assert ld.run_l3(1024, tmp_path) == 0
    assert [c[0] for c in calls] == ["L3off", "L3on"]
    assert calls[1][2] == {"off_errors": 2, "off_run": "l3off-mock-001"}
    calls.clear()
    monkeypatch.setattr(sc, "run_scenario", lambda *a, **k: 2)
    assert ld.run_l3(1024, tmp_path / "other") == 2


def test_real_pace_stays_under_the_cloudflare_limit():
    """C12: a request can make two Cloudflare entries (T1 then T2), and C2 allows rate_limiting_limit per interval."""
    cf = json.loads((sc.ROOT / "config" / "cloudflare_gateway.json").read_text(encoding="utf-8"))["api_settings"]
    assert 2 * sc.REAL_PACE_PER_MIN * cf["rate_limiting_interval"] / 60 < cf["rate_limiting_limit"]
    assert sc.REAL_PACE_PER_MIN <= sc.client.REAL_MAX_PER_MIN  # TRD 10's cap still holds
