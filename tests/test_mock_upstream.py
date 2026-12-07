"""Each fault mode of the mock upstream, checked with a stdlib HTTP client against a real server on an ephemeral port."""
import importlib.util
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import gateway_core as gc

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("mock_server", ROOT / "mock_upstream" / "server.py")
ms = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ms)

BODY = {"model": "gateway-default", "messages": [{"role": "user", "content": "hello there"}], "max_tokens": 16}


@pytest.fixture
def base():
    server = ms.make_server(port=0, seed=1, hang_s=1.5)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()  # short poll: fast shutdown
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def call(base, path, body=None, method="POST", timeout=5, raw=None, headers=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def fault(base, tier, mode, p=None):
    payload = {"tier": tier, "mode": mode}
    if p is not None:
        payload["p"] = p
    return call(base, "/__admin/fault", payload)[0]


def chat(base, tier="t1", **kw):
    return call(base, f"/{tier}/v1/chat/completions", BODY, **kw)


def parsed(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def test_binds_loopback_only():
    server = ms.make_server(port=0)
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.server_close()


def test_ok_is_an_openrouter_shaped_success(base):
    status, _, raw = chat(base)
    body = json.loads(raw)
    assert status == 200 and gc.response_ok(status, body)
    assert body["model"] == "gateway-default"
    u = body["usage"]
    assert u["prompt_tokens"] > 0 and u["completion_tokens"] > 0 and u["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"]
    assert json.loads(chat(base)[2])["id"] != body["id"]


@pytest.mark.parametrize("mode,status,klass", [("500", 500, "model"), ("503", 503, "model"), ("401", 401, "account"), ("429", 429, "account")])
def test_error_modes(base, mode, status, klass):
    assert fault(base, "t1", mode) == 200
    got, headers, raw = chat(base)
    assert got == status and not gc.response_ok(got, parsed(raw))
    assert parsed(raw)["error"]["code"] == status
    assert gc.classify(got) == klass
    assert (headers.get("X-RateLimit-Remaining") == "0") == (mode == "429")


def test_malformed_is_200_with_an_unparsable_body(base):
    fault(base, "t1", "malformed")
    status, _, raw = chat(base)
    assert status == 200 and parsed(raw) is None
    assert not gc.response_ok(status, parsed(raw))


def test_empty_is_200_with_empty_content(base):
    fault(base, "t1", "empty")
    status, _, raw = chat(base)
    body = parsed(raw)
    assert status == 200 and body["choices"][0]["message"]["content"] == ""
    assert not gc.response_ok(status, body)


def test_hang_sends_nothing_until_the_client_gives_up(base):
    fault(base, "t1", "hang")
    t0 = time.monotonic()
    with pytest.raises((TimeoutError, urllib.error.URLError)):
        chat(base, timeout=0.3)
    assert time.monotonic() - t0 < 1.4  # the client's timeout fired, not the server's hang_s


def test_flaky_mixes_500_and_ok(base):
    fault(base, "t1", "flaky")
    statuses = [chat(base)[0] for _ in range(40)]
    assert set(statuses) == {200, 500}


def test_probability_zero_never_fires_and_one_always_fires(base):
    fault(base, "t1", "503", 0)
    assert {chat(base)[0] for _ in range(10)} == {200}
    fault(base, "t1", "503", 1)
    assert {chat(base)[0] for _ in range(10)} == {503}


def test_tiers_are_independent_and_back_to_ok(base):
    fault(base, "t1", "503")
    assert chat(base, "t1")[0] == 503 and chat(base, "t2")[0] == 200
    fault(base, "t1", "ok")
    assert chat(base, "t1")[0] == 200


def test_fault_sequence_is_repeatable_for_a_seed():
    def run(seed):
        st = ms.MockState(seed)
        st.set_fault("t1", "flaky", None)
        return [st.next_action("t1") for _ in range(30)]

    assert run(7) == run(7)
    assert set(run(7)) == {"ok", "500"}


def test_stats_count_every_request_by_tier_and_action(base):
    fault(base, "t2", "503")
    chat(base, "t1")
    chat(base, "t1")
    chat(base, "t2")
    status, _, raw = call(base, "/__admin/stats", method="GET")
    assert status == 200 and json.loads(raw) == {"t1": {"total": 2, "ok": 2}, "t2": {"total": 1, "503": 1}}


@pytest.mark.parametrize("payload", [
    {"tier": "t9", "mode": "ok"}, {"tier": "t1", "mode": "bogus"}, {"tier": "t1", "mode": "503", "p": 2},
    {"tier": "t1", "mode": "503", "p": -0.1}, {"tier": "t1", "mode": "503", "p": True}, {"tier": "t1", "mode": "503", "p": "1"},
    {"mode": "ok"}, [], "x",
])
def test_admin_rejects_bad_fault_requests(base, payload):
    assert call(base, "/__admin/fault", payload)[0] == 400


def test_non_json_body_is_400_and_unknown_path_is_404(base):
    assert call(base, "/t1/v1/chat/completions", raw=b"not json")[0] == 400
    assert call(base, "/t3/v1/chat/completions", BODY)[0] == 404
    assert call(base, "/nope", method="GET")[0] == 404


def test_captured_shows_what_arrived_but_no_secret_or_prompt_text(base):
    body = {**BODY, "reasoning": {"enabled": False}}
    headers = {
        "Authorization": "Bearer sk-secret-one",
        "cf-aig-authorization": "Bearer secret-two",
        "cf-aig-max-attempts": "1",
        "cf-aig-metadata": '{"run_id": "r1"}',
    }
    call(base, "/t2/v1/chat/completions", body, headers=headers)
    status, _, raw = call(base, "/__admin/captured", method="GET")
    (entry,) = json.loads(raw)
    assert status == 200 and entry["tier"] == "t2" and entry["path"] == "/t2/v1/chat/completions"
    assert {"authorization", "cf-aig-authorization", "cf-aig-max-attempts"} <= set(entry["header_names"])
    assert entry["cf_aig"] == {"cf-aig-max-attempts": "1", "cf-aig-metadata": '{"run_id": "r1"}'}
    assert entry["body"]["reasoning"] == {"enabled": False} and entry["body"]["max_tokens"] == 16 and "messages" not in entry["body"]
    assert entry["message_count"] == 1
    for secret in ("sk-secret-one", "secret-two", "hello there"):
        assert secret not in raw.decode()


def test_reset_clears_counts_captures_and_faults(base):
    fault(base, "t1", "503")
    chat(base)
    assert call(base, "/__admin/reset", {})[0] == 200
    assert json.loads(call(base, "/__admin/stats", method="GET")[2]) == {"t1": {"total": 0}, "t2": {"total": 0}}
    assert json.loads(call(base, "/__admin/captured", method="GET")[2]) == []
    assert chat(base)[0] == 200
