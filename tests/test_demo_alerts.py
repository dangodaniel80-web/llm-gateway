"""harness/demo_alerts.py: the pure parts of scenario A1 (spec 16): phases, the timeline and the verdict."""
from datetime import datetime, timezone

import demo_alerts as da

NOTIFY = {"LatencyFastBurn", "LatencySlowBurn", "CloudTiersDown", "ServingOnlyFromT3", "DegradedSlowBurn"}
SILENT = {"FailoverRateHigh"}


def test_phases_match_the_plan():
    assert [(p.name, p.start_s) for p in da.PHASES] == [("healthy", 0), ("t1-hang", 120), ("cloud-down", 360), ("recovered", 660)]
    assert da.PHASES[1].faults == (("t1", "hang", None),)
    assert set().union(*(p.expect for p in da.PHASES)) == NOTIFY
    assert set().union(*(p.expect_silent for p in da.PHASES)) == SILENT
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
         "DegradedSlowBurn": {"fired_s": 560, "resolved_s": 700},
         "FailoverRateHigh": {"fired_s": 180, "resolved_s": 690}}
    pops = [{"alertname": n, "status": s, "shown_s": 1.0, "shown": True} for n in NOTIFY for s in ("firing", "resolved")]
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


def test_silent_alert_with_popup_fails():
    run = good_run()
    bad_pops = run["popup_lines"] + [{"alertname": "FailoverRateHigh", "status": "firing", "shown_s": 1.0, "shown": True}]
    assert any("silent" in n.lower() for n in failed(popup_lines=bad_pops))


def test_an_absent_real_db_both_times_is_fine():
    assert failed(real_today_before=None, real_today_after=None) == []


def test_process_tree_follows_children_and_grandchildren():
    parents = {10: 1, 11: 10, 12: 11, 20: 1, 21: 20}
    assert sorted(da.process_tree(10, parents)) == [10, 11, 12]


def test_resolved_times_count_from_the_end_of_the_alerts_own_fault():
    class Rec:
        telegram = [(0, 0), (370.0, 0), (372.1, 1), (700.0, 1), (702.0, 2)]
    t = {"LatencyFastBurn": {"fired_s": 166.7, "resolved_s": 366.7}, "CloudTiersDown": {"fired_s": 366.7, "resolved_s": 671.9}}
    pops = [{"alertname": "LatencyFastBurn", "status": "resolved", "shown_s": 382.4, "shown": True},
            {"alertname": "CloudTiersDown", "status": "resolved", "shown_s": 702.3, "shown": True}]
    at = {"healthy": 0.0, "t1-hang": 120.1, "cloud-down": 360.4, "recovered": 660.5}
    m = da.measure(t, at, Rec(), pops)
    assert m["LatencyFastBurn"]["resolved_after_fault_end_s"] == 6.3
    assert m["LatencyFastBurn"]["telegram_resolved_after_fault_end_s"] == 11.7
    assert m["LatencyFastBurn"]["popup_resolved_after_fault_end_s"] == 22.0
    assert m["CloudTiersDown"]["resolved_after_fault_end_s"] == 11.4
    assert all(v is None or v >= 0 for x in m.values() for v in x.values() if isinstance(v, float))
