"""Pure policy logic for the gateway: limits, breaker, guards, classifier, cost, log record and store.

Standard library only. It must never import litellm; gateway_hooks.py is the only glue.
Time is injected (a clock returning seconds, a function returning the UTC day) so tests use a fake clock.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import socket
import sqlite3
import threading
import time
import urllib.request
from collections import deque
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Optional

log = logging.getLogger("gateway_core")
Clock = Callable[[], float]


def utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# --- Settings -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    """Plugin parameters. Defaults are the initial values of TRD sections 4 to 6."""

    client_rpm: int = 30
    upstream_rpm_cap: int = 15
    upstream_daily_cap: int = 40
    budget_usd_daily: float = 0.05
    max_tokens_ceiling: int = 256
    breaker_s: float = 60.0
    window_s: float = 60.0  # the "60 s" of C1 and C3; not an environment variable
    aliases: tuple[str, ...] = ("gateway-default",)  # model names a client may send (FR-1, FR-10)
    t3_alias: str = "gateway-t3"  # the model the hook rewrites to when routing around T1 and T2
    key_url: str = "https://openrouter.ai/api/v1/key"  # OpenRouter's own count of today's free-model requests (A10)
    reconcile_every: int = 10  # counted calls between two readings of key_url (TRD 6)

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        d = cls()

        def get(name: str, cast: Callable[[str], float], default):
            raw = env.get(name)
            if raw is None or not raw.strip():
                return default
            try:
                value = cast(raw.strip())
            except ValueError:
                raise ValueError(f"{name}={raw!r} is not a valid {cast.__name__}") from None
            if value < 0:
                raise ValueError(f"{name}={raw!r} must not be negative")
            return value

        s = cls(
            client_rpm=get("CLIENT_RPM", int, d.client_rpm),
            upstream_rpm_cap=get("UPSTREAM_RPM_CAP", int, d.upstream_rpm_cap),
            upstream_daily_cap=get("UPSTREAM_DAILY_CAP", int, d.upstream_daily_cap),
            budget_usd_daily=get("BUDGET_USD_DAILY", float, d.budget_usd_daily),
            max_tokens_ceiling=get("MAX_TOKENS_CEILING", int, d.max_tokens_ceiling),
            breaker_s=get("BREAKER_S", float, d.breaker_s),
        )
        if s.max_tokens_ceiling < 1:
            raise ValueError("MAX_TOKENS_CEILING must be at least 1")
        return s


# --- Request validation (FR-10, C5) -------------------------------------------------------------------------

class InvalidRequest(ValueError):
    """The client sent a bad request: HTTP 400, never reaches an upstream tier."""


def validate_request(body: object, s: Settings) -> dict:
    """Return a copy of the body with max_tokens defaulted and clamped; raise InvalidRequest when it is bad."""
    if not isinstance(body, dict):
        raise InvalidRequest("body must be a JSON object")
    model = body.get("model")
    if model not in s.aliases:
        raise InvalidRequest(f"unknown model {str(model)[:60]!r}; use one of: {', '.join(s.aliases)}")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise InvalidRequest("messages must be a non-empty list")
    if not all(isinstance(m, dict) and isinstance(m.get("role"), str) for m in messages):
        raise InvalidRequest("every message needs a string role")
    if body.get("stream"):
        raise InvalidRequest("streaming is not supported")
    out = dict(body)
    present = [k for k in ("max_tokens", "max_completion_tokens") if out.get(k) is not None]
    if not present:
        out["max_tokens"] = s.max_tokens_ceiling
    for key in present:
        value = out[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise InvalidRequest(f"{key} must be a positive integer")
        out[key] = min(value, s.max_tokens_ceiling)
    return out


def prompt_hash(messages: object) -> str:
    """SHA-256 of the canonical messages JSON. Rows store this, never the prompt text."""
    text = json.dumps(messages, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- Sliding window limiter (C1, C3 per-minute) -------------------------------------------------------------

class SlidingWindowLimiter:
    """Allows `limit` hits per key in any window of `window_s` seconds. A hit exactly window_s old has expired."""

    def __init__(self, limit: int, window_s: float, clock: Clock = time.monotonic) -> None:
        self._limit, self._window, self._clock = limit, window_s, clock
        # shortcut: a key is only pruned when touched; fine for a local gateway with few client ids
        self._hits: dict[str, deque[float]] = {}

    def _live(self, key: str) -> deque[float]:
        q = self._hits.setdefault(key, deque())
        cutoff = self._clock() - self._window
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    def count(self, key: str) -> int:
        return len(self._live(key))

    def record(self, key: str) -> None:
        self._live(key).append(self._clock())

    def allow(self, key: str) -> tuple[bool, float]:
        """Return (allowed, retry_after_s). An allowed call is recorded; a rejected one is not."""
        q = self._live(key)
        if len(q) < self._limit:
            q.append(self._clock())
            return True, 0.0
        retry = q[0] + self._window - self._clock() if q else self._window
        return False, max(retry, 0.0)


# --- Circuit breaker (FR-4, TRD 4.4) ------------------------------------------------------------------------

class Breaker:
    """closed -> open -> half_open -> closed. After open_s the breaker lets one probe through."""

    def __init__(self, open_s: float, clock: Clock = time.monotonic) -> None:
        self._open_s, self._clock = open_s, clock
        self._opened_at: Optional[float] = None
        self._probe_at: Optional[float] = None

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        return "half_open" if self._clock() - self._opened_at >= self._open_s else "open"

    def peek(self) -> bool:
        """Would a request be let through? No side effects."""
        state = self.state
        if state == "closed":
            return True
        if state == "open":
            return False
        # half-open: one probe at a time; a probe whose result never arrived is retried after open_s
        return self._probe_at is None or self._clock() - self._probe_at >= self._open_s

    def allow(self) -> bool:
        """Let a request through. In half-open this claims the probe."""
        if not self.peek():
            return False
        if self.state == "half_open":
            self._probe_at = self._clock()
        return True

    def on_success(self) -> None:
        if self.state != "open":  # a late success from before the breaker opened must not close it
            self._opened_at = self._probe_at = None

    def on_failure(self) -> None:
        if self.state != "open":  # failures while open do not extend the wait
            self._opened_at, self._probe_at = self._clock(), None


def breaker_label(path: Breaker, account: Breaker) -> str:
    return f"path={path.state},account={account.state}"


# --- Daily counters, quota guard (C3) and budget guard (C4) -------------------------------------------------

class GuardUnavailable(RuntimeError):
    """A guard cannot say yes (for example the quota counter could not be restored): degrade to T3 (NFR-5)."""


class DailyTotals:
    """Upstream-call count and hypothetical spend for the current UTC day; resets when the day changes."""

    def __init__(self, today: Callable[[], str] = utc_today) -> None:
        self._today = today
        self.day = today()
        self.calls = 0
        self.spend_usd = 0.0
        self.known = True

    def roll(self) -> None:
        day = self._today()
        if day != self.day:
            self.day, self.calls, self.spend_usd, self.known = day, 0, 0.0, True

    def restore(self, store: "Store") -> None:
        """Load today's counters after a restart. If that fails the counters are unknown and the guards refuse."""
        self.roll()
        try:
            self.calls, self.spend_usd = store.load_quota(self.day)
            self.known = True
        except sqlite3.Error:
            log.exception("quota counters could not be restored; routing to T3 until the UTC day changes")
            self.known = False

    def save(self, store: "Store") -> None:
        store.upsert_quota(self.day, self.calls, self.spend_usd)

    def reconcile(self, used: int) -> None:
        """Never count less than OpenRouter does. Its number lags a call by about a minute (spike S5), so max() is safe."""
        self.roll()
        self.calls = max(self.calls, used)


def fetch_free_model_used(url: str, api_key: str, timeout_s: float = 3.0) -> Optional[int]:
    """OpenRouter's count of today's free-model requests, or None when it cannot be read (the local count then stands).

    Reading it costs no quota (spike S5). Nothing but the exception's class name is logged, never the request.
    """
    try:
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            used = json.load(response)["data"]["free_model_daily_requests"]["used"]
        return used if isinstance(used, int) and not isinstance(used, bool) and used >= 0 else None
    except Exception as exc:
        log.warning("OpenRouter key endpoint not read (%s); the local count stands", type(exc).__name__)
        return None


class QuotaGuard:
    """Daily cap and per-minute cap on upstream calls. Cannot know before a call whether it will be a cache HIT."""

    def __init__(self, s: Settings, totals: DailyTotals, clock: Clock = time.monotonic) -> None:
        self._s, self._totals = s, totals
        self._rpm = SlidingWindowLimiter(s.upstream_rpm_cap, s.window_s, clock)

    def check(self) -> Optional[str]:
        """None when T1/T2 may be used, else 'quota_cap' or 'quota_rpm'."""
        self._totals.roll()
        if not self._totals.known:
            raise GuardUnavailable("quota counter unknown")
        if self._totals.calls >= self._s.upstream_daily_cap:
            return "quota_cap"
        if self._rpm.count("upstream") >= self._s.upstream_rpm_cap:
            return "quota_rpm"
        return None  # shortcut: concurrent requests can pass together; the margins (40 of 50, 15 of 20) absorb it

    def record(self, served: bool, cache_hit: bool) -> int:
        """Counting rule of TRD 6 (A10): +1 per T1/T2 attempt that returned HTTP 200, except a cache HIT. A failure counts 0."""
        self._totals.roll()
        if served and not cache_hit:
            self._totals.calls += 1
            self._rpm.record("upstream")
        return self._totals.calls


class BudgetGuard:
    """Hypothetical dollars today against BUDGET_USD_DAILY. Checked before a request, so it can overshoot by one."""

    def __init__(self, s: Settings, totals: DailyTotals) -> None:
        self._s, self._totals = s, totals

    def check(self) -> Optional[str]:
        self._totals.roll()
        if not self._totals.known:
            raise GuardUnavailable("budget counter unknown")
        return "budget" if self._totals.spend_usd >= self._s.budget_usd_daily else None

    def add(self, cost_usd: float) -> None:
        self._totals.roll()
        self._totals.spend_usd += cost_usd


@dataclass(frozen=True)
class RouteDecision:
    around: bool  # True: skip T1 and T2 and go straight to T3
    reason: Optional[str] = None  # quota_cap|quota_rpm|budget|breaker_path|breaker_account|guard_error


def decide_route(quota: QuotaGuard, budget: BudgetGuard, path: Breaker, account: Breaker) -> RouteDecision:
    """Pre-call routing. Any guard error degrades to T3, never to an unguarded upstream call (NFR-5)."""
    try:
        reason = quota.check() or budget.check()
        if reason:
            return RouteDecision(True, reason)
        if not path.peek():
            return RouteDecision(True, "breaker_path")
        if not account.peek():
            return RouteDecision(True, "breaker_account")
        path.allow()  # claim the half-open probe only once both breakers agree
        account.allow()
        return RouteDecision(False)
    except Exception:
        log.exception("guard error; routing to T3")
        return RouteDecision(True, "guard_error")


# --- Failure classification (TRD 4.2) and SLO success -------------------------------------------------------

PROVIDER_THROTTLE = "rate-limited upstream"  # OpenRouter's wording for a throttled provider; seen in a direct 429 body (S1a, S5)


def classify(status: Optional[int], exc: Optional[BaseException] = None, tier: str = "T1") -> str:
    """Class of one failed attempt: model, path, account, caller or local.

    status is None when no HTTP response arrived. Exceptions are matched by name because this module cannot
    import litellm; the names LiteLLM really raises are confirmed in spike S4 [TEST S4].
    """
    if tier == "T3":
        return "local"
    if status is None:
        name = type(exc).__name__ if exc is not None else ""
        if isinstance(exc, (ConnectionError, socket.gaierror)) or any(k in name for k in ("Connect", "Resolution")):
            return "path"
        return "model"  # a read timeout or anything else with no response
    if status == 429 and PROVIDER_THROTTLE in str(exc).lower():
        return "model"  # the model's own provider is throttled, not our account (A9, spike F15)
    if status in (401, 402, 403, 429):
        return "account"
    if status in (400, 413, 422):
        return "caller"
    return "model"  # 5xx, other 4xx, and a 200 whose body could not be parsed


def failure_outcome(exc: BaseException, tier: str) -> tuple[str, bool, str]:
    """(outcome, got_http_response, error_class) of one failed attempt.

    LiteLLM reports a refused connection as status 500 and a timeout as 408 although no HTTP response arrived (spike
    S4), so those are matched by class name in the exception's MRO; every other exception keeps its own status.
    """
    names = {c.__name__ for c in type(exc).__mro__}
    status = getattr(exc, "status_code", None)
    if names & {"Timeout", "APITimeoutError", "APIConnectionError"} or not isinstance(status, int):
        status = None
    if status is not None:
        outcome = f"error_{status}"
    elif names & {"Timeout", "APITimeoutError", "TimeoutError"}:
        outcome = "error_timeout"
    elif names & {"APIConnectionError", "ConnectionError"}:
        outcome = "error_connect"
    else:
        outcome = "error_other"
    return outcome, status is not None, classify(status, exc, tier)


def response_ok(status: int, body: object) -> bool:
    """SLO success (TRD 8): HTTP 200 and a non-empty choices[0].message.content."""
    if status != 200 or not isinstance(body, dict):
        return False
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return False
    return isinstance(content, str) and content.strip() != ""


# --- Hypothetical cost (C4, TRD 8) --------------------------------------------------------------------------

@dataclass(frozen=True)
class ReferencePrice:
    model: str
    prompt_usd_per_token: float
    completion_usd_per_token: float
    date: str
    source: str


def load_reference_price(path: str | Path) -> ReferencePrice:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return ReferencePrice(
        model=data["model"],
        prompt_usd_per_token=float(data["prompt_usd_per_token"]),
        completion_usd_per_token=float(data["completion_usd_per_token"]),
        date=data["date"],
        source=data["source"],
    )


def hyp_cost(prompt_tokens: Optional[int], completion_tokens: Optional[int], price: ReferencePrice, cache_hit: bool = False) -> float:
    """Hypothetical dollars at the reference price. A cache HIT costs 0."""
    if cache_hit:
        return 0.0
    return (prompt_tokens or 0) * price.prompt_usd_per_token + (completion_tokens or 0) * price.completion_usd_per_token


# --- The log row (TRD 7, 4.5) -------------------------------------------------------------------------------

@dataclass
class Attempt:
    """One try against one tier. outcome is 'ok' for any HTTP success; SLO success is decided by response_ok."""

    tier: str  # T1|T2|T3
    outcome: str  # ok | error_<status> | error_timeout | error_connect | ...
    ms: int
    reached_network: bool
    cache_status: str = "NA"
    error_class: Optional[str] = None  # classify() result for a failed attempt; None when it succeeded


def update_breakers(attempts: list[Attempt], path: Breaker, account: Breaker) -> None:
    """Feed one request's T1/T2 attempts to the breakers (TRD 4.2, 4.4).

    A success proves the path; it proves the account only when it was not a cache HIT (a HIT never reached OpenRouter).
    A path or account failure opens that breaker. If both T1 and T2 failed and neither failure was the caller's or the
    account's, the path breaker opens as well, so a hung cloud path stops costing both timeouts.
    """
    cloud = [a for a in attempts if a.tier in ("T1", "T2")]
    for a in cloud:
        if a.outcome == "ok":
            path.on_success()
            if a.cache_status != "HIT":
                account.on_success()
        elif a.error_class == "path":
            path.on_failure()
        elif a.error_class == "account":
            account.on_failure()
    failed = [a for a in cloud if a.outcome != "ok"]
    if len(cloud) >= 2 and len(failed) == len(cloud) and all(a.error_class in ("model", "path") for a in failed):
        path.on_failure()


@dataclass
class RequestRecord:
    """One row of the requests table. Field names are the column names (a test keeps them in step)."""

    request_id: str
    ts_utc: str
    mode: str
    http_status: int
    success: int
    run_id: Optional[str] = None
    scenario: Optional[str] = None
    client_id: Optional[str] = None
    model_alias: Optional[str] = None
    tier_served: Optional[str] = None
    upstream_model: Optional[str] = None
    intentional_reject: int = 0
    error_class: Optional[str] = None
    attempts_json: Optional[str] = None
    attempt_count: int = 0
    first_attempt_ok: Optional[int] = None
    upstream_calls: int = 0
    failover_reason: Optional[str] = None
    routed_around: int = 0
    route_reason: Optional[str] = None
    total_ms: Optional[int] = None
    serving_attempt_ms: Optional[int] = None
    failover_ms: Optional[int] = None
    t3_cold: Optional[int] = None
    cache_status: str = "NA"
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    cost_actual_usd: float = 0.0
    cost_hyp_usd: float = 0.0
    quota_used_after: Optional[int] = None
    breaker_state: Optional[str] = None
    prompt_hash: Optional[str] = None
    cf_log_id: Optional[str] = None
    log_version: int = 1

    def apply_attempts(self, attempts: list[Attempt], total_ms: int) -> None:
        """Fill the fields derived from the attempt list (TRD 4.5): failover_ms = total_ms - serving_attempt_ms."""
        self.total_ms = total_ms
        self.attempt_count = len(attempts)
        self.attempts_json = json.dumps(
            [{"tier": a.tier, "outcome": a.outcome, "ms": a.ms, "reached_network": int(a.reached_network)} for a in attempts]
        )
        self.upstream_calls = sum(  # the quota counter's unit (A10): a 200 from T1 or T2 that was not a cache HIT
            1 for a in attempts if a.tier in ("T1", "T2") and a.outcome == "ok" and a.cache_status != "HIT"
        )
        failed = [a for a in attempts if a.outcome != "ok"]
        self.failover_reason = failed[0].outcome if failed else None
        served = next((a for a in reversed(attempts) if a.outcome == "ok"), None)
        if served is not None:
            self.tier_served, self.serving_attempt_ms = served.tier, served.ms
            self.failover_ms = max(total_ms - served.ms, 0)
        if attempts and not (self.routed_around or self.intentional_reject):
            self.first_attempt_ok = int(attempts[0].outcome == "ok")


# --- SQLite store (FR-11, NFR-5) ----------------------------------------------------------------------------

_COLUMNS = [f.name for f in fields(RequestRecord)]
_INSERT = f"INSERT INTO requests ({', '.join(_COLUMNS)}) VALUES ({', '.join(':' + c for c in _COLUMNS)})"
_UPSERT = (
    "INSERT INTO quota_state (day_utc, upstream_calls, hyp_spend_usd) VALUES (?, ?, ?) "
    "ON CONFLICT(day_utc) DO UPDATE SET upstream_calls = excluded.upstream_calls, hyp_spend_usd = excluded.hyp_spend_usd"
)
_COUNT_ADD = (
    "INSERT INTO counters (run_id, name, value) VALUES (?, ?, ?) "
    "ON CONFLICT(run_id, name) DO UPDATE SET value = value + excluded.value"
)


class Store:
    """Best-effort log writer: one thread, one queue, one transaction per row. It never raises to the caller.

    Two counters (NFR-5), `log_errors` and `policy_errors`, are kept in memory and saved per run in the `counters` table. A
    saved count is added in the same transaction as the next successful write; a count made while the file is unwritable
    therefore waits for the next good write, and is lost if the process is killed first.
    """

    def __init__(self, db_path: str | Path, schema_path: str | Path | None = None) -> None:
        self._path = str(db_path)
        self._schema = Path(schema_path or Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")
        self._q: queue.Queue = queue.Queue()
        self._err_lock = threading.Lock()
        self._closed = False
        self.log_errors = 0
        self.policy_errors = 0
        self._unsaved: dict[tuple[str, str], int] = {}  # (run_id or '', counter name) -> count not yet in the database
        self._conn: Optional[sqlite3.Connection] = None
        try:
            self._conn = self._connect()
        except sqlite3.Error:
            self._count_error()
            log.exception("log database could not be opened; rows will be dropped and counted")
        self._thread = threading.Thread(target=self._run, name="gateway-store", daemon=True)
        self._thread.start()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, check_same_thread=False, timeout=5)
        conn.executescript(self._schema)
        return conn

    def _bump(self, name: str, run_id: Optional[str]) -> None:
        with self._err_lock:
            setattr(self, name, getattr(self, name) + 1)
            key = (run_id or "", name)
            self._unsaved[key] = self._unsaved.get(key, 0) + 1

    def _count_error(self, run_id: Optional[str] = None) -> None:
        self._bump("log_errors", run_id)

    def count_policy_error(self, run_id: Optional[str] = None) -> None:
        """A hook failed and the gateway carried on (fail open, or degraded to T3)."""
        self._bump("policy_errors", run_id)
        if not self._closed:
            self._q.put(("counts", None))

    def put(self, record: RequestRecord) -> None:
        try:
            if self._closed:
                raise RuntimeError("store is closed")
            self._q.put(("row", asdict(record)))
        except Exception:
            self._count_error(getattr(record, "run_id", None))

    def upsert_quota(self, day: str, calls: int, spend_usd: float) -> None:
        if self._closed:
            self._count_error()
            return
        self._q.put(("quota", (day, calls, spend_usd)))

    def load_quota(self, day: str) -> tuple[int, float]:
        """Today's counters, or (0, 0.0) if there is no row. Raises sqlite3.Error if the file cannot be read."""
        conn = sqlite3.connect(self._path, timeout=5)
        try:
            row = conn.execute("SELECT upstream_calls, hyp_spend_usd FROM quota_state WHERE day_utc = ?", (day,)).fetchone()
        finally:
            conn.close()
        return (int(row[0]), float(row[1])) if row else (0, 0.0)

    def flush(self, timeout_s: float = 10.0) -> bool:
        """Wait until everything queued so far is written. False if it took longer than timeout_s."""
        deadline = time.monotonic() + timeout_s
        while self._q.unfinished_tasks:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True

    def close(self, timeout_s: float = 10.0) -> None:
        self.flush(timeout_s)
        if not self._closed:
            self._q.put(("counts", None))  # last chance to save counts that were waiting for a good write
            self.flush(timeout_s)
        self._closed = True
        self._q.put(None)
        self._thread.join(timeout_s)
        self._drop_connection()

    def _drop_connection(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def _run(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is None:
                    return
                self._write(*item)
            except Exception:
                if item[0] != "counts":  # a failed save of counts is not a lost row; the counts stay unsaved and are tried again
                    self._count_error(item[1].get("run_id") if item[0] == "row" else None)
                log.exception("log write failed; the row is dropped")
                self._drop_connection()  # reconnect on the next write
            finally:
                self._q.task_done()

    def _write(self, kind: str, payload) -> None:
        conn = self._conn or self._connect()
        self._conn = conn
        with self._err_lock:
            saving = dict(self._unsaved)
        with conn:
            if kind == "row":
                conn.execute(_INSERT, payload)
            elif kind == "quota":
                conn.execute(_UPSERT, payload)
            for (run_id, name), n in saving.items():
                conn.execute(_COUNT_ADD, (run_id, name, n))
        with self._err_lock:  # committed: take what was saved off the waiting list (new counts may have arrived meanwhile)
            for key, n in saving.items():
                if self._unsaved[key] > n:
                    self._unsaved[key] -= n
                else:
                    del self._unsaved[key]
