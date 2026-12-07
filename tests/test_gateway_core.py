"""Unit tests for gateway_core. Time is a fake clock; no network, no litellm."""
import json
import socket
import sqlite3
import subprocess
import sys
from dataclasses import asdict, fields, replace
from datetime import datetime
from pathlib import Path

import pytest

import gateway_core as gc

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "gateway" / "schema.sql"


class FakeClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


@pytest.fixture
def clock():
    return FakeClock()


def settings(**kw) -> gc.Settings:
    return replace(gc.Settings(), **kw)


# --- Settings, validation, hash -----------------------------------------------------------------------------

def test_settings_defaults_are_the_trd_values():
    s = gc.Settings()
    assert (s.client_rpm, s.upstream_rpm_cap, s.upstream_daily_cap) == (30, 15, 40)
    assert (s.budget_usd_daily, s.max_tokens_ceiling, s.breaker_s) == (0.05, 256, 60.0)


def test_settings_from_env_reads_and_defaults():
    assert gc.Settings.from_env({}) == gc.Settings()
    s = gc.Settings.from_env({"CLIENT_RPM": "10", "BREAKER_S": "0.5", "BUDGET_USD_DAILY": "0", "UPSTREAM_DAILY_CAP": " 7 "})
    assert (s.client_rpm, s.breaker_s, s.budget_usd_daily, s.upstream_daily_cap) == (10, 0.5, 0.0, 7)
    assert gc.Settings.from_env({"CLIENT_RPM": "", "BREAKER_S": "  "}) == gc.Settings()  # blank means default


@pytest.mark.parametrize("env", [
    {"CLIENT_RPM": "abc"}, {"CLIENT_RPM": "1.5"}, {"UPSTREAM_DAILY_CAP": "-1"},
    {"BREAKER_S": "-0.1"}, {"MAX_TOKENS_CEILING": "0"},
])
def test_settings_from_env_rejects_bad_values(env):
    with pytest.raises(ValueError):
        gc.Settings.from_env(env)


GOOD = {"model": "gateway-default", "messages": [{"role": "user", "content": "hi"}]}


def test_validate_defaults_max_tokens_and_does_not_mutate():
    body = dict(GOOD)
    out = gc.validate_request(body, gc.Settings())
    assert out["max_tokens"] == 256
    assert "max_tokens" not in body and out is not body


@pytest.mark.parametrize("key", ["max_tokens", "max_completion_tokens"])
def test_validate_clamps_to_ceiling_not_rejects(key):
    s = gc.Settings()
    assert gc.validate_request({**GOOD, key: 100_000}, s)[key] == 256
    assert gc.validate_request({**GOOD, key: 100}, s)[key] == 100
    assert gc.validate_request({**GOOD, key: 256}, s)[key] == 256


def test_validate_max_completion_tokens_alone_is_not_given_a_second_key():
    out = gc.validate_request({**GOOD, "max_completion_tokens": 50}, gc.Settings())
    assert out["max_completion_tokens"] == 50 and "max_tokens" not in out


def test_validate_both_token_keys_are_clamped():
    out = gc.validate_request({**GOOD, "max_tokens": 999, "max_completion_tokens": 999}, gc.Settings())
    assert out["max_tokens"] == out["max_completion_tokens"] == 256


def test_validate_null_max_tokens_counts_as_absent():
    assert gc.validate_request({**GOOD, "max_tokens": None}, gc.Settings())["max_tokens"] == 256


@pytest.mark.parametrize("body", [
    None, [], "x", {},
    {"messages": GOOD["messages"]},
    {**GOOD, "model": "other"},
    {**GOOD, "messages": []},
    {**GOOD, "messages": "hi"},
    {**GOOD, "messages": ["hi"]},
    {**GOOD, "messages": [{"content": "no role"}]},
    {**GOOD, "messages": [{"role": 3}]},
    {**GOOD, "stream": True},
    {**GOOD, "max_tokens": 0},
    {**GOOD, "max_tokens": -5},
    {**GOOD, "max_tokens": "5"},
    {**GOOD, "max_tokens": 5.5},
    {**GOOD, "max_tokens": True},
    {**GOOD, "max_completion_tokens": 0},
])
def test_validate_rejects(body):
    with pytest.raises(gc.InvalidRequest):
        gc.validate_request(body, gc.Settings())


def test_validate_stream_false_and_null_are_fine():
    assert gc.validate_request({**GOOD, "stream": False}, gc.Settings())
    assert gc.validate_request({**GOOD, "stream": None}, gc.Settings())


def test_validate_unknown_model_message_is_bounded():
    with pytest.raises(gc.InvalidRequest) as e:
        gc.validate_request({**GOOD, "model": "x" * 500}, gc.Settings())
    assert len(str(e.value)) < 200


def test_validate_uses_configured_aliases():
    s = settings(aliases=("a", "b"))
    assert gc.validate_request({**GOOD, "model": "b"}, s)
    with pytest.raises(gc.InvalidRequest):
        gc.validate_request(GOOD, s)


def test_prompt_hash():
    m = [{"role": "user", "content": "secret prompt é"}]
    h = gc.prompt_hash(m)
    assert len(h) == 64 and int(h, 16) >= 0
    assert "secret" not in h
    assert h == gc.prompt_hash([{"content": "secret prompt é", "role": "user"}])  # key order does not matter
    assert h != gc.prompt_hash([{"role": "user", "content": "secret prompt e"}])


def test_utc_helpers_format():
    assert datetime.strptime(gc.utc_today(), "%Y-%m-%d")
    now = gc.utc_now_iso()
    assert now.endswith("Z") and datetime.fromisoformat(now.replace("Z", "+00:00")).utcoffset().total_seconds() == 0


# --- Sliding window limiter ---------------------------------------------------------------------------------

def test_limiter_window_edges(clock):
    lim = gc.SlidingWindowLimiter(3, 60, clock)
    assert [lim.allow("a")[0] for _ in range(3)] == [True, True, True]
    ok, retry = lim.allow("a")
    assert not ok and retry == pytest.approx(60)
    clock.advance(59.9)
    ok, retry = lim.allow("a")
    assert not ok and retry == pytest.approx(0.1)
    clock.advance(0.1)  # the oldest hit is now exactly window_s old: expired
    assert lim.allow("a") == (True, 0.0)


def test_limiter_rejected_calls_are_not_recorded(clock):
    lim = gc.SlidingWindowLimiter(1, 60, clock)
    lim.allow("a")
    for _ in range(5):
        lim.allow("a")
    assert lim.count("a") == 1
    clock.advance(60)
    assert lim.allow("a")[0]


def test_limiter_limit_zero_always_rejects(clock):
    ok, retry = gc.SlidingWindowLimiter(0, 60, clock).allow("a")
    assert not ok and retry == 60


def test_limiter_keys_are_independent_and_record_counts(clock):
    lim = gc.SlidingWindowLimiter(1, 60, clock)
    assert lim.allow("a")[0] and lim.allow("b")[0] and not lim.allow("a")[0]
    lim.record("c")
    lim.record("c")  # record does not check the limit
    assert lim.count("c") == 2


# --- Breaker ------------------------------------------------------------------------------------------------

def test_breaker_full_cycle_with_single_probe(clock):
    b = gc.Breaker(60, clock)
    assert b.state == "closed" and b.allow()
    b.on_failure()
    assert b.state == "open" and not b.peek() and not b.allow()
    clock.advance(59.9)
    assert b.state == "open"
    clock.advance(0.1)
    assert b.state == "half_open" and b.peek()
    assert b.peek()  # peek claims nothing
    assert b.allow()  # claims the probe
    assert not b.allow() and not b.peek()  # one probe at a time
    b.on_success()
    assert b.state == "closed" and b.allow() and b.allow()


def test_breaker_failed_probe_reopens_for_a_full_period(clock):
    b = gc.Breaker(60, clock)
    b.on_failure()
    clock.advance(60)
    assert b.allow()
    b.on_failure()
    assert b.state == "open"
    clock.advance(59.9)
    assert b.state == "open"
    clock.advance(0.1)
    assert b.state == "half_open" and b.allow()


def test_breaker_stale_probe_is_retried(clock):
    b = gc.Breaker(60, clock)
    b.on_failure()
    clock.advance(60)
    assert b.allow()  # the probe's result never arrives
    clock.advance(59.9)
    assert not b.allow()
    clock.advance(0.1)
    assert b.allow()


def test_breaker_success_while_open_is_ignored(clock):
    b = gc.Breaker(60, clock)
    b.on_failure()
    clock.advance(10)
    b.on_success()  # a late success from before it opened
    assert b.state == "open"


def test_breaker_failure_while_open_does_not_extend(clock):
    b = gc.Breaker(60, clock)
    b.on_failure()
    clock.advance(30)
    b.on_failure()
    clock.advance(30)
    assert b.state == "half_open"


def test_breaker_success_when_closed_is_a_no_op_and_label(clock):
    p, a = gc.Breaker(60, clock), gc.Breaker(60, clock)
    p.on_success()
    a.on_failure()
    assert gc.breaker_label(p, a) == "path=closed,account=open"


# --- Daily totals, quota guard, budget guard ----------------------------------------------------------------

class Day:
    def __init__(self, d="2026-12-07"):
        self.d = d

    def __call__(self):
        return self.d


def make_quota(clock, day=None, **kw):
    day = day or Day()
    s = settings(**kw)
    totals = gc.DailyTotals(day)
    return s, totals, gc.QuotaGuard(s, totals, clock), day


def test_quota_counting_rule(clock):
    _, totals, q, _ = make_quota(clock)
    assert q.record(served=True, cache_hit=False) == 1
    assert q.record(served=True, cache_hit=True) == 1  # a Cloudflare HIT is not counted
    assert q.record(served=False, cache_hit=False) == 1  # failed, refused or timed out: not counted (A10)
    assert q.record(served=False, cache_hit=True) == 1
    assert q.record(served=True, cache_hit=False) == 2
    assert totals.calls == 2


def test_daily_totals_reconcile_takes_the_larger_count(clock):
    day = Day()
    t = gc.DailyTotals(day)
    t.calls = 5
    t.reconcile(3)
    assert t.calls == 5  # never lowers the local count
    t.reconcile(9)
    assert t.calls == 9
    day.d = "2026-12-08"
    t.reconcile(2)
    assert t.calls == 2  # a new UTC day rolls first, then takes OpenRouter's number


def test_fetch_free_model_used_reads_the_counter_and_survives_failure():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["auth"] = self.headers.get("Authorization")
            body = b'{"data": {"free_model_daily_requests": {"used": 13, "limit": 50, "remaining": 37}}}'
            if self.path == "/bad":
                body = b'{"data": {}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        assert gc.fetch_free_model_used(base + "/key", "k") == 13
        assert seen["auth"] == "Bearer k"
        assert gc.fetch_free_model_used(base + "/bad", "k") is None
    finally:
        srv.shutdown()
        srv.server_close()
    assert gc.fetch_free_model_used(f"http://127.0.0.1:{srv.server_port}/key", "k", timeout_s=0.5) is None  # server is gone


def test_quota_daily_cap(clock):
    _, _, q, _ = make_quota(clock, upstream_daily_cap=3, upstream_rpm_cap=100)
    for _ in range(3):
        assert q.check() is None
        q.record(True, False)
    assert q.check() == "quota_cap"


def test_quota_per_minute_cap_then_recovers(clock):
    _, _, q, _ = make_quota(clock, upstream_rpm_cap=2)
    q.record(True, False)
    q.record(True, False)
    assert q.check() == "quota_rpm"
    clock.advance(60)
    assert q.check() is None


def test_quota_daily_cap_wins_over_rpm(clock):
    _, _, q, _ = make_quota(clock, upstream_daily_cap=2, upstream_rpm_cap=2)
    q.record(True, False)
    q.record(True, False)
    assert q.check() == "quota_cap"


def test_quota_rolls_over_at_utc_midnight(clock):
    _, totals, q, day = make_quota(clock, upstream_daily_cap=1, upstream_rpm_cap=100)
    q.record(True, False)
    assert q.check() == "quota_cap"
    day.d = "2026-12-08"
    assert q.check() is None and totals.calls == 0 and totals.day == "2026-12-08"


def test_quota_unknown_counter_raises_until_the_day_changes(clock):
    _, totals, q, day = make_quota(clock)
    totals.known = False
    with pytest.raises(gc.GuardUnavailable):
        q.check()
    day.d = "2026-12-08"
    assert q.check() is None and totals.known


def test_budget_overshoots_by_one(clock):
    s = settings(budget_usd_daily=0.01)
    totals = gc.DailyTotals(Day())
    b = gc.BudgetGuard(s, totals)
    assert b.check() is None
    b.add(0.009)
    assert b.check() is None  # still under, so the next request is allowed...
    b.add(0.009)  # ...and may take the total past the budget
    assert totals.spend_usd == pytest.approx(0.018)
    assert b.check() == "budget"


def test_budget_trips_at_exactly_the_budget_and_resets_next_day():
    day = Day()
    totals = gc.DailyTotals(day)
    b = gc.BudgetGuard(settings(budget_usd_daily=0.01), totals)
    b.add(0.01)
    assert b.check() == "budget"
    day.d = "2026-12-08"
    assert b.check() is None


def test_budget_unknown_counter_raises():
    totals = gc.DailyTotals(Day())
    totals.known = False
    with pytest.raises(gc.GuardUnavailable):
        gc.BudgetGuard(gc.Settings(), totals).check()


# --- Routing decision ---------------------------------------------------------------------------------------

def rig(clock, **kw):
    s, totals, q, day = make_quota(clock, **kw)
    return q, gc.BudgetGuard(s, totals), gc.Breaker(60, clock), gc.Breaker(60, clock), totals


def test_route_goes_upstream_when_everything_is_clear(clock):
    q, b, p, a, _ = rig(clock)
    assert gc.decide_route(q, b, p, a) == gc.RouteDecision(False, None)


def test_route_reasons_and_precedence(clock):
    q, b, p, a, totals = rig(clock, upstream_daily_cap=1, budget_usd_daily=0.01)
    totals.calls, totals.spend_usd = 1, 1.0
    p.on_failure()
    a.on_failure()
    assert gc.decide_route(q, b, p, a).reason == "quota_cap"  # quota before budget
    totals.calls = 0
    assert gc.decide_route(q, b, p, a).reason == "budget"  # budget before breakers
    totals.spend_usd = 0.0
    assert gc.decide_route(q, b, p, a).reason == "breaker_path"  # path before account
    p = gc.Breaker(60, clock)  # path closed again
    assert gc.decide_route(q, b, p, a).reason == "breaker_account"


def test_route_quota_rpm_reason(clock):
    q, b, p, a, _ = rig(clock, upstream_rpm_cap=1)
    q.record(True, False)
    d = gc.decide_route(q, b, p, a)
    assert d == gc.RouteDecision(True, "quota_rpm")


def test_route_claims_the_probe_only_when_it_goes_upstream(clock):
    q, b, p, a, totals = rig(clock, upstream_daily_cap=1)
    p.on_failure()
    clock.advance(60)  # path half-open
    totals.calls = 1  # quota blocks
    assert gc.decide_route(q, b, p, a).reason == "quota_cap"
    assert p.peek()  # probe not consumed by a request that never went upstream
    totals.calls = 0
    a.on_failure()  # account open: still routes around, still no probe claimed
    assert gc.decide_route(q, b, p, a).reason == "breaker_account"
    assert p.peek()


def test_route_probe_is_claimed_by_the_request_that_goes_upstream(clock):
    q, b, p, a, _ = rig(clock)
    p.on_failure()
    clock.advance(60)
    assert gc.decide_route(q, b, p, a) == gc.RouteDecision(False)
    assert gc.decide_route(q, b, p, a).reason == "breaker_path"  # the probe is out; others wait


def test_route_guard_error_degrades_to_t3_not_upstream(clock):
    q, b, p, a, totals = rig(clock)
    totals.known = False
    assert gc.decide_route(q, b, p, a) == gc.RouteDecision(True, "guard_error")


def test_route_any_unexpected_exception_is_a_guard_error(clock):
    class Boom:
        def check(self):
            raise RuntimeError("boom")

    _, b, p, a, _ = rig(clock)
    assert gc.decide_route(Boom(), b, p, a) == gc.RouteDecision(True, "guard_error")


# --- Classifier and SLO success -----------------------------------------------------------------------------

@pytest.mark.parametrize("status,expected", [
    (401, "account"), (402, "account"), (403, "account"), (429, "account"),
    (400, "caller"), (413, "caller"), (422, "caller"),
    (500, "model"), (502, "model"), (503, "model"), (504, "model"), (404, "model"), (408, "model"), (200, "model"),
])
def test_classify_by_status(status, expected):
    assert gc.classify(status) == expected
    assert gc.classify(status, tier="T2") == expected


def test_classify_t3_is_always_local():
    assert gc.classify(500, tier="T3") == "local"
    assert gc.classify(None, ConnectionError(), tier="T3") == "local"


class APIConnectionError(Exception):
    pass


class DNSResolutionError(Exception):
    pass


class APITimeoutError(Exception):
    pass


@pytest.mark.parametrize("exc,expected", [
    (ConnectionRefusedError(), "path"),
    (ConnectionResetError(), "path"),
    (socket.gaierror(), "path"),
    (APIConnectionError(), "path"),
    (DNSResolutionError(), "path"),
    (TimeoutError(), "model"),
    (APITimeoutError(), "model"),
    (ValueError(), "model"),
    (None, "model"),
])
def test_classify_no_response(exc, expected):
    assert gc.classify(None, exc) == expected


def _litellm_like(status, *bases_names, msg="x"):
    """An exception whose MRO carries LiteLLM's class names, built without importing litellm."""
    cls = Exception
    for name in bases_names:
        cls = type(name, (cls,), {})
    exc = cls(msg)
    exc.status_code = status
    return exc


@pytest.mark.parametrize("exc,tier,expected", [
    # what S4 observed: a refused connection says 500 and a timeout says 408, yet neither got an HTTP response
    (_litellm_like(500, "APIError", "APIConnectionError"), "T1", ("error_connect", False, "path")),
    (_litellm_like(408, "APIError", "APIConnectionError", "APITimeoutError", "Timeout"), "T2", ("error_timeout", False, "model")),
    (_litellm_like(200, "APIError"), "T1", ("error_200", True, "model")),  # a 200 whose body could not be parsed
    (_litellm_like(429, "APIStatusError", "RateLimitError"), "T1", ("error_429", True, "account")),
    # A9: a provider-side 429 is the model's, not the account's
    (_litellm_like(429, "APIStatusError", "RateLimitError", msg="Provider returned error: temporarily rate-limited upstream"), "T1", ("error_429", True, "model")),
    (_litellm_like(401, "APIStatusError", "AuthenticationError"), "T2", ("error_401", True, "account")),
    (_litellm_like(503, "APIStatusError", "ServiceUnavailableError"), "T1", ("error_503", True, "model")),
    (_litellm_like(500, "APIStatusError", "InternalServerError"), "T3", ("error_500", True, "local")),
    (ConnectionRefusedError(), "T1", ("error_connect", False, "path")),
    (TimeoutError(), "T1", ("error_timeout", False, "model")),
    (ValueError("boom"), "T1", ("error_other", False, "model")),
])
def test_failure_outcome(exc, tier, expected):
    assert gc.failure_outcome(exc, tier) == expected


def test_response_ok():
    ok = {"choices": [{"message": {"content": "hi"}}]}
    assert gc.response_ok(200, ok)
    assert not gc.response_ok(500, ok)
    assert not gc.response_ok(201, ok)
    for body in (
        {"choices": [{"message": {"content": ""}}]},
        {"choices": [{"message": {"content": "  \n"}}]},
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"message": {}}]},
        {"choices": []},
        {"choices": None},
        {},
        "text",
        None,
    ):
        assert not gc.response_ok(200, body), body


# --- Cost ---------------------------------------------------------------------------------------------------

PRICE = gc.ReferencePrice("m", 1e-7, 3e-7, "2026-12-07", "test")


def test_hyp_cost():
    assert gc.hyp_cost(100, 50, PRICE) == pytest.approx(100 * 1e-7 + 50 * 3e-7)
    assert gc.hyp_cost(None, None, PRICE) == 0.0
    assert gc.hyp_cost(0, 10, PRICE) == pytest.approx(3e-6)
    assert gc.hyp_cost(100, 50, PRICE, cache_hit=True) == 0.0


def test_load_reference_price_from_tmp_file(tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"model": "x", "prompt_usd_per_token": "1e-7", "completion_usd_per_token": 2e-7, "date": "d", "source": "s"}))
    assert gc.load_reference_price(f) == gc.ReferencePrice("x", 1e-7, 2e-7, "d", "s")


def test_load_reference_price_missing_key_fails_loudly(tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"model": "x"}))
    with pytest.raises(KeyError):
        gc.load_reference_price(f)


def test_committed_reference_price_is_loadable_and_named():
    p = gc.load_reference_price(ROOT / "config" / "reference_price.json")
    assert p.model and p.date and p.source
    assert 0 < p.prompt_usd_per_token < 1e-3 and 0 < p.completion_usd_per_token < 1e-3  # per token, not per million


# --- Request record -----------------------------------------------------------------------------------------

def rec(**kw) -> gc.RequestRecord:
    base = dict(request_id="r1", ts_utc="2026-12-07T00:00:00.000Z", mode="mock", http_status=200, success=1)
    return gc.RequestRecord(**{**base, **kw})


def test_record_fields_equal_schema_columns():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(requests)")}
    assert cols == {f.name for f in fields(gc.RequestRecord)}


def test_apply_attempts_first_try_ok():
    r = rec()
    r.apply_attempts([gc.Attempt("T1", "ok", 300, True, "MISS")], 320)
    assert (r.tier_served, r.serving_attempt_ms, r.failover_ms, r.total_ms) == ("T1", 300, 20, 320)
    assert (r.first_attempt_ok, r.upstream_calls, r.failover_reason, r.attempt_count) == (1, 1, None, 1)
    assert json.loads(r.attempts_json) == [{"tier": "T1", "outcome": "ok", "ms": 300, "reached_network": 1}]


def test_apply_attempts_failover_to_t2():
    r = rec()
    r.apply_attempts([gc.Attempt("T1", "error_503", 200, True), gc.Attempt("T2", "ok", 100, True)], 350)
    assert (r.tier_served, r.failover_ms, r.first_attempt_ok) == ("T2", 250, 0)
    assert (r.failover_reason, r.upstream_calls, r.attempt_count) == ("error_503", 1, 2)  # A10: only the 200 counts


def test_apply_attempts_no_network_attempts_do_not_count_upstream():
    r = rec()
    r.apply_attempts(
        [gc.Attempt("T1", "error_timeout", 20000, False), gc.Attempt("T2", "error_connect", 5, False), gc.Attempt("T3", "ok", 500, False)],
        40600,
    )
    assert (r.upstream_calls, r.tier_served, r.failover_ms) == (0, "T3", 40100)


def test_apply_attempts_cache_hit_is_not_an_upstream_call():
    r = rec()
    r.apply_attempts([gc.Attempt("T1", "ok", 30, True, "HIT")], 35)
    assert r.upstream_calls == 0


def test_apply_attempts_t3_attempt_never_counts_upstream():
    r = rec()
    r.apply_attempts([gc.Attempt("T3", "ok", 900, True)], 910)
    assert r.upstream_calls == 0


def test_apply_attempts_routed_around_has_no_first_attempt_verdict():
    r = rec(routed_around=1, route_reason="quota_cap")
    r.apply_attempts([gc.Attempt("T3", "ok", 800, False)], 805)
    assert r.first_attempt_ok is None and r.tier_served == "T3"


def test_apply_attempts_all_failed_and_no_attempts():
    r = rec(http_status=502, success=0)
    r.apply_attempts([gc.Attempt("T1", "error_500", 10, True), gc.Attempt("T3", "error_timeout", 60000, False)], 60020)
    assert (r.tier_served, r.serving_attempt_ms, r.failover_ms) == (None, None, None)
    assert r.failover_reason == "error_500"
    rej = rec(http_status=400, success=0, intentional_reject=1)
    rej.apply_attempts([], 2)
    assert (rej.attempt_count, rej.attempts_json, rej.first_attempt_ok, rej.upstream_calls) == (0, "[]", None, 0)


def test_apply_attempts_failover_ms_never_negative():
    r = rec()
    r.apply_attempts([gc.Attempt("T1", "ok", 500, True)], 400)
    assert r.failover_ms == 0


# --- Schema -------------------------------------------------------------------------------------------------

def test_schema_loads_and_sets_version():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"requests", "quota_state", "counters"} <= names


@pytest.mark.parametrize("patch", [{"mode": "bogus"}, {"tier_served": "T9"}, {"success": 2}, {"cache_status": "X"}, {"intentional_reject": 3}])
def test_schema_check_constraints(patch):
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    row = asdict(rec(**patch))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(gc._INSERT, row)


# --- Store --------------------------------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    s = gc.Store(tmp_path / "t.db")
    yield s
    s.close()


def rows(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT request_id, prompt_hash, attempts_json FROM requests ORDER BY request_id").fetchall()
    finally:
        conn.close()


def test_store_writes_a_row_in_wal_mode(store, tmp_path):
    r = rec(prompt_hash="abc")
    r.apply_attempts([gc.Attempt("T1", "ok", 10, True)], 12)
    store.put(r)
    assert store.flush() and store.log_errors == 0
    assert rows(tmp_path / "t.db") == [("r1", "abc", r.attempts_json)]
    conn = sqlite3.connect(tmp_path / "t.db")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_schema_has_no_prompt_text_or_auth_column():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(requests)")}
    assert not {"prompt", "messages", "content", "authorization"} & cols


def test_store_a_failed_write_is_counted_and_later_rows_still_land(store, tmp_path):
    store.put(rec(request_id="a"))
    store.put(rec(request_id="a"))  # duplicate primary key: the INSERT fails
    store.put(rec(request_id="b"))
    assert store.flush()
    assert store.log_errors == 1
    assert [r[0] for r in rows(tmp_path / "t.db")] == ["a", "b"]


def test_store_survives_its_connection_being_closed_underneath(store, tmp_path):
    store.put(rec(request_id="a"))
    assert store.flush()
    store._conn.close()  # simulates a dead handle; reaching into the private attribute on purpose
    store.put(rec(request_id="b"))
    assert store.flush()
    store.put(rec(request_id="c"))
    assert store.flush()
    assert store.log_errors == 1
    assert [r[0] for r in rows(tmp_path / "t.db")] == ["a", "c"]


def test_store_put_after_close_and_junk_never_raise_and_are_counted(tmp_path):
    s = gc.Store(tmp_path / "c.db")
    s.put(None)  # not a record
    assert s.log_errors == 1
    s.close()
    s.put(rec())
    s.upsert_quota("2026-12-07", 1, 0.0)
    assert s.log_errors == 3


def test_store_unopenable_database_degrades_instead_of_raising(tmp_path):
    s = gc.Store(tmp_path)  # a directory is not a database file
    assert s.log_errors == 1
    s.put(rec())
    assert s.flush()
    assert s.log_errors == 2
    s.count_policy_error("r1")
    s.close()  # trying to save the waiting counts must neither hang nor count as a lost row
    assert (s.log_errors, s.policy_errors) == (2, 1)


# --- Counters (amendment B1) -----------------------------------------------------------------------------------

def counters(path):
    conn = sqlite3.connect(path)
    try:
        return {(r, n): v for r, n, v in conn.execute("SELECT run_id, name, value FROM counters")}
    finally:
        conn.close()


def test_policy_errors_are_saved_per_run_and_unattributed_ones_under_empty_run(store, tmp_path):
    store.count_policy_error("r1")
    store.count_policy_error("r1")
    store.count_policy_error()
    assert store.flush() and store.policy_errors == 3
    assert counters(tmp_path / "t.db") == {("r1", "policy_errors"): 2, ("", "policy_errors"): 1}


def test_a_log_error_is_saved_with_the_next_good_write_under_the_lost_rows_run(store, tmp_path):
    store.put(rec(request_id="a", run_id="r9"))
    store.put(rec(request_id="a", run_id="r9"))  # duplicate key: this write fails and rolls back
    store.put(rec(request_id="b", run_id="r9"))
    assert store.flush() and store.log_errors == 1
    assert counters(tmp_path / "t.db") == {("r9", "log_errors"): 1}
    store.upsert_quota("2026-12-07", 1, 0.0)
    assert store.flush()
    assert counters(tmp_path / "t.db") == {("r9", "log_errors"): 1}  # saved once, not added again


def test_counts_add_up_across_restarts(tmp_path):
    for _ in range(2):
        s = gc.Store(tmp_path / "t.db")
        s.count_policy_error("r1")
        s.close()
    assert counters(tmp_path / "t.db") == {("r1", "policy_errors"): 2}


def test_close_saves_log_errors_that_were_waiting_for_a_good_write(tmp_path):
    s = gc.Store(tmp_path / "t.db")
    s.put(rec(request_id="a", run_id="r1"))
    s.put(rec(request_id="a", run_id="r1"))  # fails; nothing writes after it
    assert s.flush() and s.log_errors == 1
    s.close()
    assert counters(tmp_path / "t.db") == {("r1", "log_errors"): 1}


def test_counting_after_close_never_raises(tmp_path):
    s = gc.Store(tmp_path / "t.db")
    s.close()
    s.count_policy_error("r1")
    assert s.policy_errors == 1


def test_a_version_1_database_gains_the_counters_table_and_keeps_its_data(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    conn.execute(gc._INSERT, asdict(rec(request_id="old")))
    conn.execute(gc._UPSERT, ("2026-12-07", 14, 0.5))
    conn.executescript("DROP TABLE counters; PRAGMA user_version = 1;")  # what a file written before B1 looks like
    conn.commit()
    conn.close()
    s = gc.Store(path)
    assert s.flush() and s.log_errors == 0
    assert s.load_quota("2026-12-07") == (14, 0.5)
    s.close()
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    assert conn.execute("SELECT request_id FROM requests").fetchall() == [("old",)]
    assert conn.execute("SELECT COUNT(*) FROM counters").fetchone()[0] == 0
    conn.close()


def test_load_quota_without_a_row_is_zero(store):
    assert store.load_quota("2026-12-07") == (0, 0.0)


def test_upsert_quota_overwrites_not_adds(store):
    store.upsert_quota("2026-12-07", 1, 0.001)
    store.upsert_quota("2026-12-07", 5, 0.004)
    assert store.flush()
    assert store.load_quota("2026-12-07") == (5, 0.004)
    assert store.load_quota("2026-12-06") == (0, 0.0)


def test_quota_counters_survive_a_restart(tmp_path, clock):
    day = Day()
    s = gc.Settings(upstream_daily_cap=5, upstream_rpm_cap=100)
    totals = gc.DailyTotals(day)
    guard, budget = gc.QuotaGuard(s, totals, clock), gc.BudgetGuard(s, totals)
    store = gc.Store(tmp_path / "real.db")
    for _ in range(5):
        guard.record(True, False)
        budget.add(0.002)
        totals.save(store)
    store.close()

    store2 = gc.Store(tmp_path / "real.db")  # the gateway restarts
    totals2 = gc.DailyTotals(day)
    totals2.restore(store2)
    assert (totals2.calls, totals2.known) == (5, True)
    assert totals2.spend_usd == pytest.approx(0.01)
    assert gc.QuotaGuard(s, totals2, clock).check() == "quota_cap"
    store2.close()


def test_quota_restore_ignores_a_previous_day(tmp_path):
    store = gc.Store(tmp_path / "d.db")
    store.upsert_quota("2026-12-06", 40, 0.04)
    assert store.flush()
    totals = gc.DailyTotals(Day("2026-12-07"))
    totals.restore(store)
    assert (totals.calls, totals.spend_usd, totals.known) == (0, 0.0, True)
    store.close()


def test_unreadable_quota_counter_routes_to_t3(tmp_path, clock):
    store = gc.Store(tmp_path)  # a directory: cannot be read
    totals = gc.DailyTotals(Day())
    totals.restore(store)
    assert totals.known is False
    s = gc.Settings()
    d = gc.decide_route(gc.QuotaGuard(s, totals, clock), gc.BudgetGuard(s, totals), gc.Breaker(60, clock), gc.Breaker(60, clock))
    assert d == gc.RouteDecision(True, "guard_error")
    store.close()


# --- Architecture rule --------------------------------------------------------------------------------------

def test_core_does_not_import_litellm():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import gateway_core; "
        "bad = [m for m in sys.modules if m == 'litellm' or m.startswith('litellm.')]; "
        "sys.exit(1 if bad else 0)"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT / "gateway")], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# --- Breaker updates from one request's attempts ------------------------------------------------------------

def att(tier, klass=None, cache="NA", ms=10):
    return gc.Attempt(tier, "ok" if klass is None else f"error_{klass}", ms, True, cache, klass)


def breakers(clock):
    return gc.Breaker(60, clock), gc.Breaker(60, clock)


@pytest.mark.parametrize("attempts,path_open,account_open", [
    ([att("T1", "model")], False, False),  # only T1 tried: model-level failure opens nothing
    ([att("T1", "model"), att("T2")], False, False),  # T2 served
    ([att("T1", "model"), att("T2", "model")], True, False),  # both failed: the path breaker
    ([att("T1", "path"), att("T2", "path")], True, False),
    ([att("T1", "path")], True, False),
    ([att("T1", "account"), att("T2", "account")], False, True),
    ([att("T1", "account")], False, True),
    ([att("T1", "model"), att("T2", "account")], False, True),  # not both model-level
    ([att("T1", "caller"), att("T2", "caller")], False, False),
    ([att("T1", "caller"), att("T2", "model")], False, False),
    ([att("T1", "model"), att("T2", "model"), att("T3")], True, False),  # T3 serving does not undo it
    ([att("T3")], False, False),  # routed around
    ([], False, False),
])
def test_update_breakers_table(clock, attempts, path_open, account_open):
    p, a = breakers(clock)
    gc.update_breakers(attempts, p, a)
    assert (p.state == "open", a.state == "open") == (path_open, account_open)


def test_update_breakers_t3_failure_is_ignored(clock):
    p, a = breakers(clock)
    gc.update_breakers([att("T3", "local")], p, a)
    assert p.state == a.state == "closed"


def test_update_breakers_probe_success_closes_both(clock):
    p, a = breakers(clock)
    p.on_failure()
    a.on_failure()
    clock.advance(60)
    assert p.allow() and a.allow()  # the probe
    gc.update_breakers([att("T1", cache="MISS")], p, a)
    assert (p.state, a.state) == ("closed", "closed")


def test_update_breakers_cache_hit_proves_the_path_not_the_account(clock):
    p, a = breakers(clock)
    p.on_failure()
    a.on_failure()
    clock.advance(60)
    assert p.allow() and a.allow()
    gc.update_breakers([att("T1", cache="HIT")], p, a)
    assert (p.state, a.state) == ("closed", "half_open")


def test_update_breakers_failed_probe_reopens_for_a_full_period(clock):
    p, a = breakers(clock)
    p.on_failure()
    clock.advance(60)
    assert p.allow()
    gc.update_breakers([att("T1", "path"), att("T2", "path")], p, a)
    assert p.state == "open"
    clock.advance(59.9)
    assert p.state == "open"
