r"""Prometheus exporter over the gateway's SQLite log (Milestone 10, docs/monitoring-spec.md section 7).

    .\.venv\Scripts\python.exe monitoring\exporter.py --db data\mock-<run_id>.db --daily-cap 100000 --gateway-url http://127.0.0.1:4000

It reads the run's database read-only and never calls an upstream; its only call to the gateway is GET /health/liveliness.
Normally started by scripts/run_monitoring.ps1, on 127.0.0.1:9108.
"""
import argparse
import sqlite3
import time
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Optional

from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, HistogramMetricFamily, InfoMetricFamily
from prometheus_client.registry import Collector
from prometheus_client.utils import floatToGoString

LATENCY_THRESHOLD_MS = 5000  # spec 8: a successful answer within 5 s is good
CLOUD = ("T1", "T2")
DURATION_BUCKETS_S = (0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 10, 15, 20, 30, 60, 120)  # 5 s is a bucket edge: the latency SLO
ABSORBED = ("log_errors", "policy_errors")
SLOS = ("availability", "latency", "degraded")
BREAKERS, BREAKER_STATES = ("path", "account"), ("closed", "open", "half_open")


def classify(row: Mapping[str, object]) -> dict[str, Optional[str]]:
    """The request's event for each SLO of spec 8: "good", "bad", or None when it does not count for that SLO."""
    if row["intentional_reject"] or row["error_class"] == "caller":
        return {"availability": None, "latency": None, "degraded": None}
    ok = bool(row["success"])
    latency = None
    if ok and row["total_ms"] is not None:
        latency = "good" if row["total_ms"] <= LATENCY_THRESHOLD_MS else "bad"
    degraded = None
    if row["tier_served"] == "T3" or row["routed_around"]:
        degraded = "bad"
    elif row["tier_served"] in CLOUD:
        degraded = "good"
    return {"availability": "good" if ok else "bad", "latency": latency, "degraded": degraded}


def utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Histogram:
    """Observations per bucket (not cumulative), their number and their sum, in seconds."""

    def __init__(self, buckets: tuple = DURATION_BUCKETS_S) -> None:
        self.buckets = buckets
        self.counts = [0] * len(buckets)
        self.total = 0
        self.sum_s = 0.0

    def observe(self, value_s: float) -> None:
        self.total += 1
        self.sum_s += value_s
        for i, edge in enumerate(self.buckets):
            if value_s <= edge:
                self.counts[i] += 1
                return


class GatewayLog:
    """Everything the metrics need, rebuilt from the whole log on the first poll and then kept up to date row by row.

    Reads only (file:...?mode=ro). A missing file is not an error; a failed read keeps the last values and is counted.
    """

    def __init__(self, db: Path, today: Callable[[], str] = utc_today) -> None:
        self.db, self._today = Path(db), today
        self._last_rowid = 0
        self.present = False
        self.rows_read = 0
        self.read_errors = 0
        self.last_read_ts: Optional[float] = None
        self.requests: Counter = Counter()
        self.slo: Counter = Counter()
        self.durations: dict[str, Histogram] = {}
        self.failovers: Counter = Counter()
        self.failover_durations = Histogram()
        self.cost_hyp_usd = 0.0
        self.breaker: dict[str, str] = {}
        self.last_row_ts: Optional[float] = None
        self.quota_used_today = 0
        self.hyp_spend_usd_today = 0.0
        self.absorbed = dict.fromkeys(ABSORBED, 0)

    def poll(self) -> None:
        self.present = self.db.exists()
        if not self.present:
            return
        try:
            conn = sqlite3.connect(self.db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                conn.row_factory = sqlite3.Row
                rows = conn.execute("SELECT rowid, * FROM requests WHERE rowid > ? ORDER BY rowid", (self._last_rowid,)).fetchall()
                quota = conn.execute("SELECT upstream_calls, hyp_spend_usd FROM quota_state WHERE day_utc = ?", (self._today(),)).fetchone()
                absorbed = _absorbed(conn)
            finally:
                conn.close()
        except sqlite3.Error:
            self.read_errors += 1
            return
        for r in rows:
            self._add(r)
        self.quota_used_today, self.hyp_spend_usd_today = (int(quota[0]), float(quota[1])) if quota else (0, 0.0)
        self.absorbed = absorbed
        self.last_read_ts = time.time()

    def _add(self, r: sqlite3.Row) -> None:
        self._last_rowid = r["rowid"]
        self.rows_read += 1
        tier = r["tier_served"]
        self.requests[(tier or "none", str(int(r["success"])), r["error_class"] or "none", r["route_reason"] or "none", r["cache_status"] or "NA")] += 1
        for slo, result in classify(r).items():
            if result:
                self.slo[(slo, result)] += 1
        if tier and r["total_ms"] is not None:
            self.durations.setdefault(tier, Histogram()).observe(r["total_ms"] / 1000)
        if tier and r["first_attempt_ok"] == 0:
            self.failovers[tier] += 1
            if r["failover_ms"] is not None:
                self.failover_durations.observe(r["failover_ms"] / 1000)
        self.cost_hyp_usd += r["cost_hyp_usd"] or 0.0
        if r["breaker_state"]:
            self.breaker = dict(part.split("=", 1) for part in r["breaker_state"].split(","))
        self.last_row_ts = datetime.fromisoformat(r["ts_utc"]).timestamp()


def _absorbed(conn: sqlite3.Connection) -> dict[str, int]:
    """The gateway's own error counters, all runs in the file. A file from before schema version 2 has none."""
    try:
        found = dict(conn.execute("SELECT name, SUM(value) FROM counters GROUP BY name").fetchall())
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        found = {}
    return {name: int(found.get(name) or 0) for name in ABSORBED}


def probe_gateway(url: str, timeout_s: float = 1.0) -> bool:
    """True when the gateway's liveness endpoint answers 2xx. It calls no model (spec 7.3)."""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health/liveliness", timeout=timeout_s) as r:
            return 200 <= r.status < 300
    except Exception:  # refused, timed out, an HTTP error: all mean "not answering"
        return False


def info_labels(db: Path, mode: str, run_id: str, daily_cap: int) -> dict[str, str]:
    """The info metric's labels: the database's file name only, never its full path."""
    return {"db": Path(db).name, "mode": mode, "run_id": run_id or "", "daily_cap": str(daily_cap)}


def _buckets(h: Histogram) -> list:
    out, running = [], 0
    for edge, n in zip(h.buckets, h.counts):
        running += n
        out.append((floatToGoString(edge), running))
    return out + [("+Inf", h.total)]


class GatewayCollector(Collector):
    """Reads the log on every scrape and yields the metrics of spec 7.2 and 7.3."""

    def __init__(self, log: GatewayLog, probe: Optional[Callable[[], bool]], daily_cap: int, info: dict[str, str]) -> None:
        self.log, self.probe, self.daily_cap, self.info = log, probe, daily_cap, info
        self.seen_up = False

    def collect(self):
        log = self.log
        log.poll()
        requests = CounterMetricFamily("gateway_requests_total", "Logged requests.",
                                       labels=["tier_served", "success", "error_class", "route_reason", "cache_status"])
        for key, n in sorted(log.requests.items()):
            requests.add_metric(list(key), n)
        yield requests
        slo = CounterMetricFamily("gateway_slo_events_total", "SLO events (spec 8): good or bad, per SLO.", labels=["slo", "result"])
        for name in SLOS:  # every series from the start, so rate() sees the first bad event of a run
            for result in ("good", "bad"):
                slo.add_metric([name, result], log.slo[(name, result)])
        yield slo
        durations = HistogramMetricFamily("gateway_request_duration_seconds", "total_ms of served requests.", labels=["tier_served"])
        for tier, h in sorted(log.durations.items()):
            durations.add_metric([tier], _buckets(h), h.sum_s)
        yield durations
        failovers = CounterMetricFamily("gateway_failovers_total", "Served requests whose first attempt failed.", labels=["tier_served"])
        for tier, n in sorted(log.failovers.items()):
            failovers.add_metric([tier], n)
        yield failovers
        failover_time = HistogramMetricFamily("gateway_failover_duration_seconds", "failover_ms of those requests.")
        failover_time.add_metric([], _buckets(log.failover_durations), log.failover_durations.sum_s)
        yield failover_time
        breaker = GaugeMetricFamily("gateway_breaker_state", "1 for the state in the newest row that has one.", labels=["breaker", "state"])
        for b in BREAKERS:
            for state in BREAKER_STATES:
                breaker.add_metric([b, state], float(log.breaker.get(b) == state))
        yield breaker
        yield GaugeMetricFamily("gateway_last_row_timestamp_seconds", "ts_utc of the newest row.", value=log.last_row_ts or 0)
        yield GaugeMetricFamily("gateway_quota_used_today", "quota_state.upstream_calls today (UTC).", value=log.quota_used_today)
        yield GaugeMetricFamily("gateway_quota_daily_cap", "The cap the gateway runs with.", value=self.daily_cap)
        yield GaugeMetricFamily("gateway_hyp_spend_usd_today", "quota_state.hyp_spend_usd today (UTC).", value=log.hyp_spend_usd_today)
        yield CounterMetricFamily("gateway_cost_hyp_usd_total", "Sum of cost_hyp_usd.", value=log.cost_hyp_usd)
        absorbed = CounterMetricFamily("gateway_absorbed_errors_total", "The gateway's own counters table, all runs.", labels=["name"])
        for name in ABSORBED:
            absorbed.add_metric([name], log.absorbed[name])
        yield absorbed
        if self.probe is not None:
            up = bool(self.probe())
            self.seen_up = self.seen_up or up
            yield GaugeMetricFamily("gateway_up", "1 if /health/liveliness answered.", value=float(up))
            yield GaugeMetricFamily("gateway_seen_up", "1 once the gateway has answered since the exporter started.", value=float(self.seen_up))
        yield GaugeMetricFamily("gateway_log_present", "1 if the database file exists.", value=float(log.present))
        yield CounterMetricFamily("gateway_exporter_read_errors", "Reads of the log that failed.", value=log.read_errors)
        yield GaugeMetricFamily("gateway_exporter_last_read_timestamp_seconds", "Time of the last successful read.", value=log.last_read_ts or 0)
        yield CounterMetricFamily("gateway_exporter_rows_read", "Rows read since the exporter started.", value=log.rows_read)
        yield InfoMetricFamily("gateway_exporter", "What the exporter reads.", value=self.info)


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Serve the gateway's log as Prometheus metrics on 127.0.0.1.")
    p.add_argument("--db", type=Path, required=True, help="data\\mock-<run_id>.db or data\\real.db (read-only)")
    p.add_argument("--daily-cap", type=int, required=True, help="the UPSTREAM_DAILY_CAP the gateway runs with")
    p.add_argument("--gateway-url", default="", help="e.g. http://127.0.0.1:4000; empty: no liveness probe")
    p.add_argument("--port", type=int, default=9108)
    p.add_argument("--mode", choices=("mock", "real"), default=None, help="default: real for real.db, else mock")
    p.add_argument("--run-id", default="")
    a = p.parse_args(argv)
    mode = a.mode or ("real" if a.db.name == "real.db" else "mock")
    registry = CollectorRegistry()
    probe = (lambda: probe_gateway(a.gateway_url)) if a.gateway_url else None
    registry.register(GatewayCollector(GatewayLog(a.db), probe, a.daily_cap, info_labels(a.db, mode, a.run_id, a.daily_cap)))
    start_http_server(a.port, addr="127.0.0.1", registry=registry)
    print(f"exporter on 127.0.0.1:{a.port}: {a.db.name} ({mode}), daily cap {a.daily_cap}, probe {a.gateway_url or 'off'}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
