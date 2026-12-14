"""harness/demo_alerts.py: the pure parts of scenario A1 (spec 16): phases, the timeline and the verdict."""
from datetime import datetime, timezone

import demo_alerts as da

EXPECTED = {"LatencyFastBurn", "LatencySlowBurn", "CloudTiersDown", "ServingOnlyFromT3", "DegradedSlowBurn"}


def test_phases_match_the_plan():
    assert [(p.name, p.start_s) for p in da.PHASES] == [("healthy", 0), ("t1-hang", 120), ("cloud-down", 360), ("recovered", 660)]
    assert da.PHASES[1].faults == (("t1", "hang", None),)
    assert set().union(*(p.expect for p in da.PHASES)) == EXPECTED
    assert da.END_MAX_S == 1020


def test_transitions_find_first_fire_and_the_resolve_after_it():
    polls = [(100, frozenset()), (130, frozenset({"A"})), (140, frozenset({"A", "B"})), (700, frozenset({"B"})), (710, frozenset({"B"}))]
    assert da.transitions(polls) == {"A": {"fired_s": 130, "resolved_s": 700}, "B": {"fired_s": 140, "resolved_s": None}}


def test_rises_are_the_polls_where_a_counter_went_up():
    assert da.rises([(0, 0), (1, 0), (2, 1), (3, 1), (4, 3)]) == [2, 4]


def test_popups_are_timed_from_the_run_start():
    start = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)
    lines = [{"alertname": "LatencyFastBurn", "status": "firing", "shown_utc": "2026-12-14T10:03:05.250Z", "shown": True}]
    assert da.popups(lines, start) == [{"alertname": "LatencyFastBurn", "status": "firing", "shown_s": 185.25, "shown": True}]


def good_run() -> dict:
    t = {"LatencyFastBurn": {"fired_s": 200, "resolved_s": 400}, "LatencySlowBurn": {"fired_s": 260, "resolved_s": 450},
         "CloudTiersDown": {"fired_s": 370, "resolved_s": 720}, "ServingOnlyFromT3": {"fired_s": 430, "resolved_s": 730},
         "DegradedSlowBurn": {"fired_s": 560, "resolved_s": 700}}
    pops = [{"alertname": n, "status": s, "shown_s": 1.0, "shown": True} for n in EXPECTED for s in ("firing", "resolved")]
    return dict(t=t, phases=da.PHASES, telegram_sent=10, telegram_failed=0, popup_lines=pops, mock_counts={"t1": 50, "t2": 40},
                log_attempts={"t1": 50, "t2": 40}, real_today_before=7, real_today_after=7)


def failed(**changes) -> list:
    return [c.name for c in da.judge(**{**good_run(), **changes}) if not c.ok]


def test_a_run_that_meets_every_expectation_passes():
    assert failed() == []


def test_each_broken_expectation_fails_its_own_check():
    run = good_run()
    early = {**run["t"], "LatencyFastBurn": {"fired_s": 60, "resolved_s": 400}}
    assert any("healthy" in n for n in failed(t=early))
    missing = {k: v for k, v in run["t"].items() if k != "DegradedSlowBurn"}
    assert any("DegradedSlowBurn" in n for n in failed(t=missing))
    stuck = {**run["t"], "CloudTiersDown": {"fired_s": 370, "resolved_s": None}}
    assert any("resolved" in n for n in failed(t=stuck))
    extra = {**run["t"], "AvailabilityFastBurn": {"fired_s": 380, "resolved_s": 400}}
    assert any("no other alert" in n for n in failed(t=extra))
    assert any("Telegram" in n for n in failed(telegram_failed=1))
    assert any("Telegram" in n for n in failed(telegram_sent=9))
    no_resolved = [p for p in run["popup_lines"] if not (p["alertname"] == "ServingOnlyFromT3" and p["status"] == "resolved")]
    assert any("pop-up" in n for n in failed(popup_lines=no_resolved))
    assert any("upstream" in n for n in failed(mock_counts={"t1": 51, "t2": 40}))
    assert any("real.db" in n for n in failed(real_today_after=8))


def test_an_absent_real_db_both_times_is_fine():
    assert failed(real_today_before=None, real_today_after=None) == []


def test_process_tree_follows_children_and_grandchildren():
    parents = {10: 1, 11: 10, 12: 11, 20: 1, 21: 20}
    assert sorted(da.process_tree(10, parents)) == [10, 11, 12]
