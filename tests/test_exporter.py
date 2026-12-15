"""monitoring/exporter.py: the SLO classifier, the read-only log reader and the metrics it exposes."""
import exporter as ex

DEFAULTS = dict(request_id="r", ts_utc="2026-12-14T10:00:00.000Z", mode="mock", run_id="t", scenario="s", client_id="c",
                model_alias="gateway-default", tier_served="T1", upstream_model="m", http_status=200, success=1,
                intentional_reject=0, error_class=None, attempts_json="[]", attempt_count=1, first_attempt_ok=1,
                upstream_calls=1, failover_reason=None, routed_around=0, route_reason=None, total_ms=100,
                serving_attempt_ms=100, failover_ms=0, t3_cold=None, cache_status="NA", prompt_tokens=10,
                completion_tokens=20, cost_actual_usd=0.0, cost_hyp_usd=0.0, quota_used_after=1,
                breaker_state="path=closed,account=closed", prompt_hash="h", cf_log_id=None, log_version=1)
NONE = {"availability": None, "latency": None, "degraded": None}


def row(**kw) -> dict:
    return {**DEFAULTS, **kw}


# --- The SLO classifier (spec 8) ----------------------------------------------------------------------------

def test_rejects_and_caller_errors_count_for_no_slo():
    assert ex.classify(row(success=0, http_status=429, intentional_reject=1, error_class="rate_limited", tier_served=None)) == NONE
    assert ex.classify(row(success=0, http_status=400, error_class="caller", tier_served=None)) == NONE


def test_latency_boundary_is_inclusive_at_5000_ms():
    assert ex.LATENCY_THRESHOLD_MS == 5000
    assert ex.classify(row(total_ms=5000))["latency"] == "good"
    assert ex.classify(row(total_ms=5001))["latency"] == "bad"


def test_failed_request_is_bad_for_availability_and_absent_from_latency_and_degraded():
    c = ex.classify(row(success=0, http_status=502, error_class="model", tier_served=None, total_ms=5513))
    assert c == {"availability": "bad", "latency": None, "degraded": None}


def test_degraded_is_t3_or_routed_around():
    assert ex.classify(row(tier_served="T2"))["degraded"] == "good"
    assert ex.classify(row(tier_served="T3"))["degraded"] == "bad"
    assert ex.classify(row(tier_served="T3", routed_around=1, route_reason="breaker_path"))["degraded"] == "bad"
    assert ex.classify(row(success=0, http_status=502, tier_served=None, routed_around=1, route_reason="guard_error"))["degraded"] == "bad"


def test_empty_content_is_a_failure():  # HTTP 200 with no content is success 0 in the log (TRD 8)
    assert ex.classify(row(http_status=200, success=0, error_class="model"))["availability"] == "bad"


def test_a_healthy_t1_answer_is_good_everywhere():
    assert ex.classify(row()) == {"availability": "good", "latency": "good", "degraded": "good"}


# --- The log reader (spec 7.1) -------------------------------------------------------------------------------

import hashlib  # noqa: E402
import itertools  # noqa: E402
import sqlite3  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

SCHEMA = Path(__file__).resolve().parent.parent / "gateway" / "schema.sql"
_ids = itertools.count()


def make_db(tmp_path: Path) -> Path:
    db = tmp_path / "mock-t.db"
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    conn.close()
    return db


def insert(db: Path, **kw) -> None:
    r = row(request_id=f"r{next(_ids)}", **kw)
    with sqlite3.connect(db) as conn:
        conn.execute(f"INSERT INTO requests ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})", list(r.values()))
    conn.close()


def execute(db: Path, sql: str, *args) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute(sql, args)
    conn.close()


REJECT = dict(tier_served=None, upstream_model=None, http_status=429, success=0, intentional_reject=1, error_class="rate_limited",
              attempts_json="[]", attempt_count=0, first_attempt_ok=None, upstream_calls=0, total_ms=2, serving_attempt_ms=None,
              failover_ms=None, breaker_state=None, quota_used_after=None)


def three_rows(db: Path) -> None:
    insert(db, total_ms=120)
    insert(db, tier_served="T2", first_attempt_ok=0, attempt_count=2, failover_reason="error_500", failover_ms=400, total_ms=900)
    insert(db, **REJECT)


def test_counts_match_the_rows(tmp_path):
    db = make_db(tmp_path)
    three_rows(db)
    log = ex.GatewayLog(db)
    log.poll()
    assert log.rows_read == 3
    assert log.requests == {("T1", "1", "none", "none", "NA"): 1, ("T2", "1", "none", "none", "NA"): 1,
                            ("none", "0", "rate_limited", "none", "NA"): 1}
    assert log.slo[("availability", "good")] == 2 and log.slo[("latency", "good")] == 2 and log.slo[("degraded", "good")] == 2
    assert log.failovers == {"T2": 1}
    assert log.failover_durations.total == 1 and log.failover_durations.sum_s == pytest.approx(0.4)
    assert log.durations["T1"].total == 1 and log.durations["T2"].sum_s == pytest.approx(0.9)


def test_new_rows_are_read_once(tmp_path):
    db = make_db(tmp_path)
    three_rows(db)
    log = ex.GatewayLog(db)
    log.poll()
    insert(db, tier_served="T3", total_ms=300)
    log.poll()
    log.poll()
    assert log.rows_read == 4
    assert log.requests[("T3", "1", "none", "none", "NA")] == 1
    assert log.slo[("degraded", "bad")] == 1


def test_a_new_reader_rebuilds_the_same_totals(tmp_path):
    db = make_db(tmp_path)
    three_rows(db)
    insert(db, cost_hyp_usd=0.000063)
    first = ex.GatewayLog(db)
    first.poll()
    second = ex.GatewayLog(db)
    second.poll()
    assert (second.requests, second.slo, second.cost_hyp_usd) == (first.requests, first.slo, first.cost_hyp_usd)


def test_breaker_comes_from_the_newest_row_that_has_one(tmp_path):
    db = make_db(tmp_path)
    log = ex.GatewayLog(db)
    log.poll()
    assert log.breaker == {}
    insert(db, breaker_state="path=closed,account=closed")
    insert(db, tier_served="T3", breaker_state="path=open,account=closed")
    insert(db, **REJECT)
    log.poll()
    assert log.breaker == {"path": "open", "account": "closed"}


def test_last_row_timestamp_is_the_newest_rows_start(tmp_path):
    db = make_db(tmp_path)
    insert(db, ts_utc="2026-12-14T10:00:00.000Z")
    insert(db, ts_utc="2026-12-14T10:00:05.500Z")
    log = ex.GatewayLog(db)
    log.poll()
    assert log.last_row_ts == pytest.approx(1797242405.5)


def test_quota_is_today_only(tmp_path):  # review focus 3: a new UTC day starts at 0
    db = make_db(tmp_path)
    execute(db, "INSERT INTO quota_state VALUES (?, ?, ?)", "2026-12-13", 39, 0.0002)
    log = ex.GatewayLog(db, today=lambda: "2026-12-14")
    log.poll()
    assert (log.quota_used_today, log.hyp_spend_usd_today) == (0, 0.0)
    execute(db, "INSERT INTO quota_state VALUES (?, ?, ?)", "2026-12-14", 5, 0.0001)
    log.poll()
    assert (log.quota_used_today, log.hyp_spend_usd_today) == (5, pytest.approx(0.0001))


def test_rows_full_of_nulls_are_counted_without_crashing(tmp_path):  # review focus 2
    db = make_db(tmp_path)
    insert(db, **{**REJECT, "total_ms": None, "cache_status": "NA", "ts_utc": "2026-12-14T10:00:00.000Z"})
    log = ex.GatewayLog(db)
    log.poll()
    assert log.requests == {("none", "0", "rate_limited", "none", "NA"): 1}
    assert log.durations == {} and log.failover_durations.total == 0 and log.breaker == {}


def test_absorbed_errors_sum_all_runs(tmp_path):
    db = make_db(tmp_path)
    for run, name, value in (("a", "log_errors", 2), ("b", "log_errors", 1), ("", "policy_errors", 4)):
        execute(db, "INSERT INTO counters VALUES (?, ?, ?)", run, name, value)
    log = ex.GatewayLog(db)
    log.poll()
    assert log.absorbed == {"log_errors": 3, "policy_errors": 4}


def test_old_schema_without_counters_reads_zero(tmp_path):  # review focus 1: a file written before schema version 2
    db = make_db(tmp_path)
    execute(db, "DROP TABLE counters")
    insert(db)
    log = ex.GatewayLog(db)
    log.poll()
    assert log.absorbed == {"log_errors": 0, "policy_errors": 0} and log.read_errors == 0 and log.rows_read == 1


def test_missing_file_is_not_an_error(tmp_path):
    log = ex.GatewayLog(tmp_path / "mock-later.db")
    log.poll()
    assert (log.present, log.read_errors, log.rows_read) == (False, 0, 0)
    assert not (tmp_path / "mock-later.db").exists()  # a read-only open must not create the file
    make_db(tmp_path).rename(tmp_path / "mock-later.db")
    insert(tmp_path / "mock-later.db")
    log.poll()
    assert (log.present, log.rows_read) == (True, 1)


def test_the_file_is_opened_read_only_and_left_unchanged(tmp_path, monkeypatch):
    db = make_db(tmp_path)
    three_rows(db)
    before = (hashlib.sha256(db.read_bytes()).hexdigest(), db.stat().st_mtime_ns)
    seen = []
    real_connect = sqlite3.connect

    def spy(target, *args, **kwargs):
        seen.append((str(target), kwargs.get("uri")))
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(ex.sqlite3, "connect", spy)
    log = ex.GatewayLog(db)
    for _ in range(3):
        log.poll()
    assert seen and all(target.endswith("?mode=ro") and uri for target, uri in seen)
    assert (hashlib.sha256(db.read_bytes()).hexdigest(), db.stat().st_mtime_ns) == before


def test_a_failed_read_keeps_the_last_values(tmp_path, monkeypatch):
    db = make_db(tmp_path)
    three_rows(db)
    log = ex.GatewayLog(db)
    log.poll()
    kept = (dict(log.requests), log.last_read_ts)

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ex.sqlite3, "connect", broken)
    log.poll()
    assert log.read_errors == 1
    assert (dict(log.requests), log.last_read_ts) == kept


# --- Metrics endpoint and liveness (spec 7.2, 7.3) ---------------------------------------------------------------

import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

from prometheus_client import CollectorRegistry, generate_latest  # noqa: E402
from prometheus_client.parser import text_string_to_metric_families  # noqa: E402

SPEC_METRICS = ("gateway_requests_total", "gateway_slo_events_total", "gateway_request_duration_seconds_bucket",
                "gateway_failovers_total", "gateway_failover_duration_seconds_bucket", "gateway_breaker_state",
                "gateway_last_row_timestamp_seconds", "gateway_quota_used_today", "gateway_quota_daily_cap",
                "gateway_hyp_spend_usd_today", "gateway_cost_hyp_usd_total", "gateway_absorbed_errors_total", "gateway_up",
                "gateway_seen_up", "gateway_log_present", "gateway_exporter_read_errors_total",
                "gateway_exporter_last_read_timestamp_seconds", "gateway_exporter_rows_read_total", "gateway_exporter_info")


def scrape(log, probe=lambda: True, cap=40, info=None) -> list:
    registry = CollectorRegistry()
    registry.register(ex.GatewayCollector(log, probe, cap, info or {"db": "mock-t.db", "mode": "mock", "run_id": "t"}))
    text = generate_latest(registry).decode()
    return [(s.name, s.labels, s.value) for fam in text_string_to_metric_families(text) for s in fam.samples]


def value(samples, metric, **labels):
    found = [v for n, l, v in samples if n == metric and all(l.get(k) == w for k, w in labels.items())]
    assert len(found) == 1, (metric, labels, found)
    return found[0]


def test_exposition_has_every_metric_of_the_spec(tmp_path):
    db = make_db(tmp_path)
    three_rows(db)
    insert(db, tier_served="T2", first_attempt_ok=0, failover_ms=300)
    names = {n for n, _, _ in scrape(ex.GatewayLog(db))}
    assert set(SPEC_METRICS) <= names, set(SPEC_METRICS) - names
    assert value(scrape(ex.GatewayLog(db), cap=40), "gateway_quota_daily_cap") == 40


def test_every_slo_series_and_absorbed_name_exists_at_zero_on_an_empty_log(tmp_path):
    samples = scrape(ex.GatewayLog(make_db(tmp_path)))
    for slo in ("availability", "latency", "degraded"):
        for result in ("good", "bad"):
            assert value(samples, "gateway_slo_events_total", slo=slo, result=result) == 0
    assert value(samples, "gateway_absorbed_errors_total", name="log_errors") == 0
    assert value(samples, "gateway_exporter_last_read_timestamp_seconds") > 0  # the empty log was read


def test_histogram_buckets_are_cumulative_and_include_5_seconds(tmp_path):
    db = make_db(tmp_path)
    for ms in (4900, 5000, 5100):
        insert(db, total_ms=ms)
    samples = scrape(ex.GatewayLog(db))
    assert value(samples, "gateway_request_duration_seconds_bucket", tier_served="T1", le="5.0") == 2
    assert value(samples, "gateway_request_duration_seconds_bucket", tier_served="T1", le="+Inf") == 3
    assert value(samples, "gateway_request_duration_seconds_count", tier_served="T1") == 3


def test_breaker_gauge_has_one_state_per_breaker(tmp_path):
    db = make_db(tmp_path)
    insert(db, breaker_state="path=open,account=closed")
    samples = scrape(ex.GatewayLog(db))
    for breaker, on in (("path", "open"), ("account", "closed")):
        states = {l["state"]: v for n, l, v in samples if n == "gateway_breaker_state" and l["breaker"] == breaker}
        assert states == {s: float(s == on) for s in ("closed", "open", "half_open")}


def test_seen_up_latches(tmp_path):
    answers = iter([True, False])
    collector_log = ex.GatewayLog(make_db(tmp_path))
    registry = CollectorRegistry()
    registry.register(ex.GatewayCollector(collector_log, lambda: next(answers), 40, {}))
    generate_latest(registry)
    text = generate_latest(registry).decode()
    samples = [(s.name, s.labels, s.value) for f in text_string_to_metric_families(text) for s in f.samples]
    assert value(samples, "gateway_up") == 0 and value(samples, "gateway_seen_up") == 1
    never = scrape(ex.GatewayLog(tmp_path / "none.db"), probe=lambda: False)
    assert value(never, "gateway_seen_up") == 0


def test_no_probe_means_no_gateway_up_series(tmp_path):
    names = {n for n, _, _ in scrape(ex.GatewayLog(make_db(tmp_path)), probe=None)}
    assert "gateway_up" not in names and "gateway_seen_up" not in names


def test_info_label_holds_the_file_name_not_the_path(tmp_path):
    db = make_db(tmp_path)
    info = ex.info_labels(db, "mock", "t", 40)
    assert info == {"db": "mock-t.db", "mode": "mock", "run_id": "t", "daily_cap": "40"}
    labels = [l for n, l, _ in scrape(ex.GatewayLog(db), info=info) if n == "gateway_exporter_info"][0]
    assert str(tmp_path) not in str(labels)


class _Stub(BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):
        self.send_response(self.status if self.path == "/health/liveliness" else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


def _serve(status: int):
    handler = type("Stub", (_Stub,), {"status": status})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_probe_gateway_against_a_local_stub():
    server, url = _serve(200)
    assert ex.probe_gateway(url) is True
    server.shutdown()
    server.server_close()
    assert ex.probe_gateway(url) is False
    server, url = _serve(500)
    assert ex.probe_gateway(url) is False
    server.shutdown()
