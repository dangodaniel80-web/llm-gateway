"""The LiteLLM glue called directly, without a proxy: a broken store or a bug in a hook must never fail a request (NFR-5)."""
import asyncio
import importlib
import sqlite3
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("litellm")
pytest.importorskip("fastapi")

T1, T2, T3 = "openrouter/test/one:free", "openrouter/test/two:free", "openai/test-three"
BODY = {"model": "gateway-default", "messages": [{"role": "user", "content": "hello there"}], "max_tokens": 16}


@pytest.fixture(scope="module")
def gh(tmp_path_factory):
    """gateway_hooks imported with a throwaway environment; its module-level handler is built from it."""
    mp = pytest.MonkeyPatch()
    for k, v in {"GATEWAY_MODE": "mock", "GATEWAY_DB": str(tmp_path_factory.mktemp("db") / "import.db"),
                 "T1_MODEL": T1, "T2_MODEL": T2, "T3_MODEL": T3}.items():
        mp.setenv(k, v)
    sys.modules.pop("gateway_hooks", None)
    module = importlib.import_module("gateway_hooks")
    yield module
    sys.modules.pop("gateway_hooks", None)
    mp.undo()


@pytest.fixture
def hooks(gh, tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_DB", str(tmp_path / "t.db"))
    h = gh.GatewayHooks()
    yield h
    h.store.close()


def run(coro):
    return asyncio.run(coro)


def request(headers=None, **over):
    return {**BODY, "metadata": {}, "proxy_server_request": {"headers": {"x-client-id": "u", **(headers or {})}}, **over}


KEY = SimpleNamespace(api_key="not-a-real-key")


def good_response(content="ok", headers=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=3, completion_tokens=1), model="served-model",
        _hidden_params={"additional_headers": headers or {}},
    )


class ExplodingStore:
    """Every write raises, the worst a log database can do."""

    def put(self, record):
        raise RuntimeError("disk full")

    def upsert_quota(self, *a):
        raise RuntimeError("disk full")

    def count_policy_error(self, run_id=None):
        raise RuntimeError("disk full")


def counters(hooks):
    assert hooks.store.flush()
    conn = sqlite3.connect(hooks.store._path)
    try:
        return conn.execute("SELECT run_id, name, value FROM counters ORDER BY run_id, name").fetchall()
    finally:
        conn.close()


def serve_one(h, data, content="ok", headers=None):
    """Drive one request through every hook the way LiteLLM does, with T1 answering."""
    run(h.async_pre_call_hook(KEY, None, data, "acompletion"))
    kwargs = {"model": T1, "metadata": data["metadata"], "extra_headers": {"cf-aig-max-attempts": "1"}}
    run(h.async_pre_call_deployment_hook(kwargs, "acompletion"))
    request_data = {"model": T1, "metadata": data["metadata"]}
    response = good_response(content, headers)
    run(h.async_post_call_success_deployment_hook(request_data, response, "acompletion"))
    run(h.async_post_call_success_hook(data, KEY, response))
    return run(h.async_post_call_response_headers_hook(data, KEY, response)), kwargs


def test_the_full_flow_merges_headers_and_returns_gateway_headers(hooks):
    data = request({"x-run-id": "r1", "x-gateway-skip-cache": "true"})
    headers, kwargs = serve_one(hooks, data)
    assert kwargs["extra_headers"]["cf-aig-max-attempts"] == "1"  # the static header survived the merge
    assert kwargs["extra_headers"]["cf-aig-skip-cache"] == "true" and "r1" in kwargs["extra_headers"]["cf-aig-metadata"]
    assert headers["x-gateway-tier"] == "T1" and headers["x-gateway-failover-reason"] == ""
    assert headers["x-gateway-request-id"] == data["metadata"]["gateway_request_id"]
    assert hooks.store.flush()
    assert hooks.store.log_errors == 0


def test_a_broken_store_does_not_fail_the_request(hooks):
    real, hooks.store = hooks.store, ExplodingStore()
    try:
        headers, _ = serve_one(hooks, request())  # no exception escaped any hook
        assert headers["x-gateway-tier"] == "T1"  # and the client still gets its headers
        assert hooks.totals.calls == 1  # the in-memory quota counter moved even though it could not be saved
    finally:
        hooks.store = real


def test_only_a_200_that_is_not_a_cache_hit_counts_against_the_quota(hooks):
    serve_one(hooks, request())
    assert hooks.totals.calls == 1
    serve_one(hooks, request(), headers={"llm_provider-cf-aig-cache-status": "HIT"})
    assert hooks.totals.calls == 1  # a Cloudflare HIT never reached OpenRouter
    data = request()
    run(hooks.async_pre_call_hook(KEY, None, data, "acompletion"))
    kwargs = {"model": T1, "metadata": data["metadata"]}
    run(hooks.async_pre_call_deployment_hook(kwargs, "acompletion"))
    run(hooks.async_post_call_failure_deployment_hook(kwargs, RuntimeError("503"), "acompletion"))
    assert hooks.totals.calls == 1  # a failed attempt does not move OpenRouter's counter (A10, S5)


def test_reconciles_with_openrouter_every_n_counted_calls(hooks, monkeypatch):
    hooks.key_url = "http://unused.invalid/key"
    reads = []
    monkeypatch.setattr(hooks, "_fetch_used", lambda: reads.append(1) or 30)
    for _ in range(hooks.settings.reconcile_every - 1):
        serve_one(hooks, request())
    assert reads == [] and hooks.totals.calls == hooks.settings.reconcile_every - 1
    serve_one(hooks, request())
    assert reads == [1] and hooks.totals.calls == 30 and hooks.since_reconcile == 0  # the larger number wins


def test_a_failed_reconcile_read_changes_nothing_and_does_not_fail_the_request(hooks, monkeypatch):
    hooks.key_url = "http://unused.invalid/key"
    monkeypatch.setattr(hooks, "_fetch_used", lambda: None)
    for _ in range(hooks.settings.reconcile_every):
        headers, _ = serve_one(hooks, request())
        assert headers["x-gateway-tier"] == "T1"
    assert hooks.totals.calls == hooks.settings.reconcile_every and hooks.since_reconcile == 0


def test_a_bug_in_pre_call_degrades_to_t3_instead_of_failing(hooks, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(hooks, "_pre_call", boom)
    data = request()
    out = run(hooks.async_pre_call_hook(KEY, None, data, "acompletion"))
    assert out["model"] == "gateway-t3" and out["metadata"]["gateway_request_id"]
    assert counters(hooks) == [("", "policy_errors", 1)]  # no request record existed yet, so no run id


def test_a_bug_in_a_deployment_hook_is_counted_under_the_requests_run_and_fails_nothing(hooks, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bug")

    data = request({"x-run-id": "r7"})
    run(hooks.async_pre_call_hook(KEY, None, data, "acompletion"))
    monkeypatch.setattr(hooks, "_cache_status", boom)
    assert run(hooks.async_post_call_success_deployment_hook({"model": T1, "metadata": data["metadata"]}, good_response(), "acompletion")) is None
    assert counters(hooks) == [("r7", "policy_errors", 1)]


def test_a_store_that_cannot_count_does_not_fail_a_hook_that_is_already_failing(hooks, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bug")

    real, hooks.store = hooks.store, ExplodingStore()
    try:
        monkeypatch.setattr(hooks, "_cache_status", boom)
        data = request()
        run(hooks.async_pre_call_hook(KEY, None, data, "acompletion"))
        assert run(hooks.async_post_call_success_deployment_hook({"model": T1, "metadata": data["metadata"]}, good_response(), "acompletion")) is None
    finally:
        hooks.store = real


def test_invalid_request_is_rejected_once_and_not_logged_twice(gh, hooks):
    data = request(model="nope")
    with pytest.raises(gh.HTTPException) as e:
        run(hooks.async_pre_call_hook(KEY, None, data, "acompletion"))
    assert e.value.status_code == 400
    # LiteLLM sends our own rejection through the failure hook as well: it must pass through untouched
    assert run(hooks.async_post_call_failure_hook(data, e.value, KEY)) is None
    assert hooks.store.flush()
    rows = sqlite3.connect(hooks.store._path).execute("SELECT http_status, error_class FROM requests").fetchall()
    assert rows == [(400, "caller")]


def test_all_failed_is_502_unless_the_last_attempt_timed_out(gh, hooks):
    class Timeout(Exception):
        status_code = 408

    class InternalServerError(Exception):
        status_code = 500

    for last_exc, expected in ((InternalServerError(), 502), (Timeout(), 504)):
        data = request()
        run(hooks.async_pre_call_hook(KEY, None, data, "acompletion"))
        for model in (T1, T2, T3):
            kwargs = {"model": model, "metadata": data["metadata"]}
            run(hooks.async_pre_call_deployment_hook(kwargs, "acompletion"))
            run(hooks.async_post_call_failure_deployment_hook(kwargs, last_exc if model == T3 else InternalServerError(), "acompletion"))
        out = run(hooks.async_post_call_failure_hook(data, InternalServerError(), KEY))
        assert isinstance(out, gh.HTTPException) and out.status_code == expected
        assert out.detail["error"]["request_id"] == data["metadata"]["gateway_request_id"]
