"""LiteLLM glue for the gateway: the only module that imports litellm. Every decision lives in gateway_core.

LiteLLM loads this file by path from beside the config, so its own directory is not on sys.path (spike S3); add it
before the sibling import. A hook never lets a logging or bookkeeping error fail a request (NFR-5). The only
exceptions that leave a hook on purpose are the 400 and 429 rejections of the pre-call hook and the clean 502/504
returned by the failure hook. Never log `data`, `kwargs` or a request: they hold the prompt and the Authorization header.
"""
# No `from __future__ import annotations` here: LiteLLM does not register this module in sys.modules, and @dataclass
# with string annotations looks the module up there (spike finding F13).
import asyncio
import hashlib
import json
import logging
import math
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger

import gateway_core as core

log = logging.getLogger("gateway_hooks")

RID_KEY = "gateway_request_id"  # request metadata key; reaches every hook of the same request (spike S3)
CF_KEY = "gateway_cf_headers"  # Cloudflare headers decided in pre-call, merged in per attempt
SETTLE_S = 2.0  # architecture 6: how long a finalizing hook waits for the last attempt's signal
KEEP_S = 120.0  # a finished request stays until the response-headers hook has read it
STALE_S = 900.0  # a request that never finished is dropped after this, so a lost event cannot leak memory
CLOUD_TIERS = ("T1", "T2")


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set; start the gateway with scripts/run_gateway.ps1")
    return value


@dataclass
class Flight:
    """One request in flight: the row being built and the attempts made so far."""

    record: core.RequestRecord
    t0: float  # monotonic time of the pre-call hook
    skip_cache: bool = False
    attempts: list[core.Attempt] = field(default_factory=list)
    open_attempt: Optional[tuple[str, float]] = None  # (tier, start) between a deployment's pre hook and its result
    headers: dict[str, str] = field(default_factory=dict)  # x-gateway-* values for the response-headers hook
    done_at: Optional[float] = None

    def close_attempt(self) -> int:
        start = self.open_attempt[1] if self.open_attempt else self.t0
        self.open_attempt = None
        return int((time.monotonic() - start) * 1000)


class GatewayHooks(CustomLogger):
    def __init__(self) -> None:
        super().__init__()
        self.settings = core.Settings.from_env()  # a bad value stops the proxy at startup, loudly
        self.mode = _env("GATEWAY_MODE")
        self.run_id = os.environ.get("GATEWAY_RUN_ID") or None
        models = {_env("T1_MODEL"): "T1", _env("T2_MODEL"): "T2", _env("T3_MODEL"): "T3"}
        if len(models) != 3:
            raise RuntimeError("T1_MODEL, T2_MODEL and T3_MODEL must be three different model strings")
        self.tiers = models
        self.price = core.load_reference_price(Path(__file__).resolve().parent.parent / "config" / "reference_price.json")
        self.store = core.Store(_env("GATEWAY_DB"))
        self.totals = core.DailyTotals()
        self.totals.restore(self.store)
        self.quota = core.QuotaGuard(self.settings, self.totals)
        self.budget = core.BudgetGuard(self.settings, self.totals)
        self.path = core.Breaker(self.settings.breaker_s)
        self.account = core.Breaker(self.settings.breaker_s)
        self.limiter = core.SlidingWindowLimiter(self.settings.client_rpm, self.settings.window_s)
        self.flights: dict[str, Flight] = {}
        self.incomplete_rows = 0
        self.since_reconcile = 0
        self.key_url: Optional[str] = self.settings.key_url if self.mode == "real" else None  # mock mode never leaves the machine
        self._apply_used(self._fetch_used())
        log.warning("gateway hooks ready: mode=%s run=%s", self.mode, self.run_id)

    # --- pre-call: validate, limit, route (FR-1, FR-10, C1, C3, C4, C5) ------------------------------------------

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        if str(call_type) not in ("completion", "acompletion"):
            return data
        rid = uuid.uuid4().hex[:16]
        try:
            return self._pre_call(data, rid, user_api_key_dict)
        except HTTPException:
            raise
        except Exception:
            log.exception("pre-call hook failed; routing to T3")
            self._policy_error(self.flights.get(rid))
            return self._degrade(data, rid)

    def _pre_call(self, data: dict, rid: str, key: Any) -> dict:
        t0 = time.monotonic()
        self._sweep(t0)
        headers = {k.lower(): v for k, v in ((data.get("proxy_server_request") or {}).get("headers") or {}).items()}
        metadata = data.setdefault("metadata", {})
        metadata[RID_KEY] = rid
        # LiteLLM strips Authorization from proxy_server_request.headers (spike F14), so the default id hashes the key object
        digest = hashlib.sha256(str(getattr(key, "api_key", "") or "").encode()).hexdigest()[:12]
        client_id = (headers.get("x-client-id") or digest)[:64]
        record = core.RequestRecord(
            request_id=rid, ts_utc=core.utc_now_iso(), mode=self.mode, http_status=0, success=0,
            run_id=(headers.get("x-run-id") or self.run_id), scenario=headers.get("x-scenario"), client_id=client_id,
            model_alias=str(data.get("model"))[:60], prompt_hash=core.prompt_hash(data.get("messages")),
        )
        flight = Flight(record, t0, skip_cache=str(headers.get("x-gateway-skip-cache", "")).lower() == "true")
        self.flights[rid] = flight
        try:
            body = {k: data[k] for k in ("model", "messages", "stream", "max_tokens", "max_completion_tokens") if k in data}
            clean = core.validate_request(body, self.settings)
        except core.InvalidRequest as e:
            raise self._reject(flight, 400, "invalid_request", "caller", str(e))
        for key in ("max_tokens", "max_completion_tokens"):
            if key in clean:
                data[key] = clean[key]
        allowed, retry_s = self.limiter.allow(client_id)
        if not allowed:
            raise self._reject(flight, 429, "rate_limited", "rate_limited", "client rate limit exceeded", retry_s)
        decision = core.decide_route(self.quota, self.budget, self.path, self.account)
        if decision.around:
            data["model"] = self.settings.t3_alias
            record.routed_around, record.route_reason = 1, decision.reason
        else:
            cf = {"cf-aig-metadata": json.dumps({k: v for k, v in (("run_id", record.run_id), ("scenario", record.scenario), ("request_id", rid)) if v})}
            if flight.skip_cache:
                cf["cf-aig-skip-cache"] = "true"
            metadata[CF_KEY] = cf
        return data

    def _degrade(self, data: dict, rid: str) -> dict:
        """The pre-call hook broke: serve from T3 and say so in the row (NFR-5)."""
        try:
            data["model"] = self.settings.t3_alias
            data.setdefault("metadata", {})[RID_KEY] = rid
            flight = self.flights.get(rid)
            if flight is not None:
                flight.record.routed_around, flight.record.route_reason = 1, "guard_error"
        except Exception:
            log.exception("could not degrade to T3")
            self._policy_error(self.flights.get(rid))
        return data

    def _policy_error(self, flight: Optional[Flight] = None) -> None:
        """Count a hook failure the gateway absorbed (NFR-5), under the request's run id when it is known."""
        try:
            self.store.count_policy_error((flight.record.run_id if flight is not None else None) or self.run_id)
        except Exception:
            log.exception("policy error could not be counted")  # called from except blocks: it must not raise either

    def _reject(self, flight: Flight, status: int, etype: str, error_class: str, message: str, retry_s: float = 0.0) -> HTTPException:
        r = flight.record
        r.http_status, r.success, r.error_class = status, 0, error_class
        r.intentional_reject = int(status == 429)
        r.total_ms = int((time.monotonic() - flight.t0) * 1000)
        flight.headers = {"x-gateway-request-id": r.request_id}
        self._complete(flight)
        extra = {"Retry-After": str(max(1, math.ceil(retry_s)))} if status == 429 else None
        return HTTPException(status_code=status, detail={"error": {"type": etype, "message": message, "request_id": r.request_id}}, headers=extra)

    # --- per attempt: the deployment hooks (spike S3: log_failure fires once per request, these fire per attempt) --

    async def async_pre_call_deployment_hook(self, kwargs, call_type):
        flight = None
        try:
            md = kwargs.get("metadata") or {}
            flight = self.flights.get(md.get(RID_KEY))
            tier = self.tiers.get(kwargs.get("model"))
            if flight is not None:
                flight.open_attempt = (tier or "?", time.monotonic())
            cf = md.get(CF_KEY)
            if cf and tier in CLOUD_TIERS:  # replacing extra_headers would drop the static cf-aig-* ones (spike F8)
                kwargs["extra_headers"] = {**(kwargs.get("extra_headers") or {}), **cf}
                return kwargs
        except Exception:
            log.exception("deployment pre-call hook failed")
            self._policy_error(flight)
        return None

    async def async_post_call_success_deployment_hook(self, request_data, response, call_type):
        flight = None
        try:
            flight, tier = self._attempt_target(request_data)
            if flight is None:
                return None
            extra = (getattr(response, "_hidden_params", None) or {}).get("additional_headers") or {}
            cache = self._cache_status(tier, extra, flight.skip_cache)
            if tier in CLOUD_TIERS and extra.get("llm_provider-cf-aig-log-id"):
                flight.record.cf_log_id = str(extra["llm_provider-cf-aig-log-id"])
            flight.attempts.append(core.Attempt(tier, "ok", flight.close_attempt(), True, cache))
            if tier in CLOUD_TIERS:
                self._count_upstream(True, cache == "HIT")
                if self.key_url and self.since_reconcile >= self.settings.reconcile_every:
                    self._apply_used(await asyncio.to_thread(self._fetch_used))  # the network read stays off the event loop
        except Exception:
            log.exception("deployment success hook failed")
            self._policy_error(flight)
        return None

    async def async_post_call_failure_deployment_hook(self, request_data, exception, call_type, fallback_depth=None):
        flight = None
        try:
            flight, tier = self._attempt_target(request_data)
            if flight is None:
                return None
            outcome, got_response, error_class = core.failure_outcome(exception, tier)
            flight.attempts.append(core.Attempt(tier, outcome, flight.close_attempt(), got_response, "NA", error_class))
            # no quota count: OpenRouter's own counter ignores failed attempts (A10, spike S5)
        except Exception:
            log.exception("deployment failure hook failed")
            self._policy_error(flight)
        return None

    def _attempt_target(self, request_data: dict) -> tuple[Optional[Flight], str]:
        flight = self.flights.get((request_data.get("metadata") or {}).get(RID_KEY))
        return flight, self.tiers.get(request_data.get("model"), "?")

    def _cache_status(self, tier: str, extra: dict, skipped: bool) -> str:
        if tier not in CLOUD_TIERS:
            return "NA"
        seen = str(extra.get("llm_provider-cf-aig-cache-status", "")).upper()
        if seen in ("HIT", "MISS"):
            return seen
        if skipped:
            return "SKIP"
        return "NA" if self.mode == "mock" else "UNKNOWN"

    def _count_upstream(self, served: bool, cache_hit: bool) -> None:
        self.quota.record(served, cache_hit)
        if served and not cache_hit:
            self.since_reconcile += 1
        self._save_totals()

    def _fetch_used(self) -> Optional[int]:
        """OpenRouter's count of today's free-model requests (a network read; real mode only, else None)."""
        if not self.key_url:
            return None
        return core.fetch_free_model_used(self.key_url, os.environ.get("OPENROUTER_API_KEY", ""))

    def _apply_used(self, used: Optional[int]) -> None:
        """Keep the higher of OpenRouter's count and ours (TRD 6, A10). Runs on the event loop, never in a worker thread."""
        self.since_reconcile = 0
        if used is None:
            return
        before = self.totals.calls
        self.totals.reconcile(used)
        if self.totals.calls != before:
            self._save_totals()
        log.warning("reconciled with OpenRouter: used=%s, counted here %s -> %s", used, before, self.totals.calls)

    def _save_totals(self) -> None:
        try:
            self.totals.save(self.store)
        except Exception:
            log.exception("quota counters could not be saved")  # the in-memory counters still guard this run (NFR-5)
            self._policy_error()

    # --- finalize: one row per request, written when the post-call hook fires ------------------------------------

    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        flight = None
        try:
            flight = self.flights.get((data.get("metadata") or {}).get(RID_KEY))
            if flight is None or flight.done_at is not None:
                return None
            await self._settle(flight)
            r = flight.record
            self._finish(flight, 200)
            try:
                content = response.choices[0].message.content
            except (AttributeError, IndexError, TypeError):
                content = None
            r.success = int(core.response_ok(200, {"choices": [{"message": {"content": content}}]}))
            if not r.success:
                r.error_class = "model"  # a 200 with no content: success to LiteLLM, failure in the SLO (TRD 4.2)
            usage = getattr(response, "usage", None)
            r.prompt_tokens, r.completion_tokens = getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None)
            r.upstream_model = getattr(response, "model", None)
            if r.tier_served in CLOUD_TIERS:  # hypothetical dollars: cloud tiers only, a cache HIT costs 0 (C4)
                r.cost_hyp_usd = core.hyp_cost(r.prompt_tokens, r.completion_tokens, self.price, r.cache_status == "HIT")
                self.budget.add(r.cost_hyp_usd)
                self._save_totals()
            r.quota_used_after = self.totals.calls
            flight.headers = {
                "x-gateway-request-id": r.request_id,
                "x-gateway-tier": r.tier_served or "",
                "x-gateway-failover-reason": r.failover_reason or "",
            }
            self._complete(flight)
        except Exception:
            log.exception("success finalization failed")
            self._policy_error(flight)
        return None

    async def async_post_call_failure_hook(self, request_data, original_exception, user_api_key_dict, traceback_str=None):
        flight = None
        try:
            flight = self.flights.get((request_data.get("metadata") or {}).get(RID_KEY))
            if flight is None or flight.done_at is not None:  # our own 400/429 comes back through here: already logged
                return None
            await self._settle(flight)
            r = flight.record
            self._finish(flight, 0)
            last = flight.attempts[-1] if flight.attempts else None
            status = 504 if last is not None and last.outcome == "error_timeout" else 502
            etype = "gateway_timeout" if status == 504 else "gateway_unavailable"
            r.http_status, r.success = status, 0
            r.error_class = (last.error_class if last is not None else None) or "model"
            r.quota_used_after = self.totals.calls
            flight.headers = {"x-gateway-request-id": r.request_id, "x-gateway-tier": "", "x-gateway-failover-reason": r.failover_reason or ""}
            self._complete(flight)
            return HTTPException(
                status_code=status,
                detail={"error": {"type": etype, "message": "all tiers failed", "request_id": r.request_id}},
            )
        except Exception:
            log.exception("failure finalization failed")
            self._policy_error(flight)
            return None

    async def _settle(self, flight: Flight) -> None:
        """Wait briefly for the last attempt's signal; if it never comes, record the attempt as unknown."""
        deadline = time.monotonic() + SETTLE_S
        while flight.open_attempt is not None and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        if flight.open_attempt is not None:
            self.incomplete_rows += 1
            log.warning("request %s: last attempt never reported; row written with outcome unknown", flight.record.request_id)
            tier = flight.open_attempt[0]
            flight.attempts.append(core.Attempt(tier, "unknown", flight.close_attempt(), False))

    def _finish(self, flight: Flight, http_status: int) -> None:
        """Fill the row from the attempts and update the breakers (TRD 4.2, 4.4)."""
        r = flight.record
        r.http_status = http_status
        r.apply_attempts(flight.attempts, int((time.monotonic() - flight.t0) * 1000))
        served = next((a for a in reversed(flight.attempts) if a.outcome == "ok"), None)
        r.cache_status = served.cache_status if served is not None else "NA"
        core.update_breakers(flight.attempts, self.path, self.account)
        r.breaker_state = core.breaker_label(self.path, self.account)

    def _complete(self, flight: Flight) -> None:
        flight.done_at = time.monotonic()
        try:
            self.store.put(flight.record)
        except Exception:
            log.exception("row could not be queued")  # a log error never fails the request (NFR-5)

    # --- response headers (FR-9) ---------------------------------------------------------------------------------

    async def async_post_call_response_headers_hook(self, data, user_api_key_dict, response, request_headers=None, litellm_call_info=None):
        flight = None
        try:
            flight = self.flights.get(((data or {}).get("metadata") or {}).get(RID_KEY))
            if flight is not None and flight.headers:
                return dict(flight.headers)
        except Exception:
            log.exception("response headers hook failed")
            self._policy_error(flight)
        return None

    def _sweep(self, now: float) -> None:
        for rid, f in list(self.flights.items()):
            if (f.done_at is not None and now - f.done_at > KEEP_S) or (f.done_at is None and now - f.t0 > STALE_S):
                del self.flights[rid]


handler = GatewayHooks()
