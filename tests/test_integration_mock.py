"""Milestone 4a integration: the real gateway process (LiteLLM plus gateway_hooks) against in-process mock upstreams.

Opt-in, because it starts LiteLLM three times (about 30 s each), so the default `pytest tests -q` skips it:

    $env:GATEWAY_INTEGRATION = '1'; .\\.venv\\Scripts\\python.exe -m pytest tests/test_integration_mock.py -q

Mock mode only: no OpenRouter or Cloudflare call, no quota. The launcher is run as a plain script (no policy bypass).
Each gateway gets its own data/mock-<run>.db, which stays behind (data/ is git-ignored). T3 is a second mock server
(model openai/mock-t3), so Ollama and its RAM are not needed.
"""
import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("GATEWAY_INTEGRATION") != "1",
    reason="opt-in: set GATEWAY_INTEGRATION=1 (starts the real proxy, about 30 s per start)",
)

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("mock_server", ROOT / "mock_upstream" / "server.py")
ms = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ms)

BODY = {"model": "gateway-default", "messages": [{"role": "user", "content": "hello there"}], "max_tokens": 16}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_mock(hang_s: float = 30.0):
    server = ms.make_server(port=0, seed=1, hang_s=hang_s)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class Gateway:
    """The launcher, run exactly as a user runs it, on a free port. Stopped with taskkill on its own process tree."""

    def __init__(self, t1_base: str, t2_base: str, t3_base: str, **env: str) -> None:
        self.run_id = f"it-{uuid.uuid4().hex[:8]}"
        self.key = f"sk-mock-{self.run_id}"
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.db = ROOT / "data" / f"mock-{self.run_id}.db"
        self._log = tempfile.TemporaryFile()
        child_env = {**os.environ, "T3_MODEL": "openai/mock-t3", "T3_API_BASE": t3_base, **env}
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-File", str(ROOT / "scripts" / "run_gateway.ps1"), "-Mode", "mock", "-RunId", self.run_id,
             "-Port", str(self.port), "-T1Base", t1_base, "-T2Base", t2_base],
            env=child_env, cwd=ROOT, stdout=self._log, stderr=subprocess.STDOUT,
        )
        self._wait_ready()

    def _tail(self) -> str:
        self._log.seek(0)
        return self._log.read().decode("utf-8", "replace")[-2500:]

    def _wait_ready(self, limit_s: float = 150.0) -> None:
        deadline = time.time() + limit_s
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"gateway exited with {self.proc.returncode}:\n{self._tail()}")
            try:
                urllib.request.urlopen(self.url + "/health/liveliness", timeout=2).read()
                return
            except OSError:
                time.sleep(1)
        self.stop()
        raise RuntimeError(f"gateway not ready after {limit_s} s:\n{self._tail()}")

    def stop(self) -> None:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True)
        self._log.close()

    def chat(self, body: object = BODY, headers: dict | None = None, key: str | None = "", timeout: float = 60.0):
        """POST a chat request. Returns (status, lower-cased response headers, parsed JSON body)."""
        token = self.key if key == "" else key
        h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
        req = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(), h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, rh, raw = r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            status, rh, raw = e.code, e.headers, e.read()
        return status, {k.lower(): v for k, v in rh.items()}, json.loads(raw)

    def row(self, request_id: str, timeout_s: float = 8.0) -> dict:
        """The log row of one request; waits for the writer thread."""
        deadline = time.time() + timeout_s
        while True:
            found = self._query("SELECT * FROM requests WHERE request_id = ?", (request_id,))
            if found or time.time() > deadline:
                assert found, f"no row for {request_id}"
                return found[0]
            time.sleep(0.1)

    def quota_calls(self, timeout_s: float = 3.0) -> int:
        time.sleep(0.3)  # the counter is written by the same thread, a moment after the row
        rows = self._query("SELECT upstream_calls FROM quota_state")
        return rows[0]["upstream_calls"] if rows else 0

    def _query(self, sql: str, args: tuple = ()) -> list[dict]:
        try:
            conn = sqlite3.connect(self.db, timeout=5)
        except sqlite3.Error:
            return []
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]
        except sqlite3.Error:
            return []
        finally:
            conn.close()


@pytest.fixture(scope="module")
def mocks():
    a, a_base = start_mock()  # T1 at /t1/v1, T2 at /t2/v1
    b, b_base = start_mock()  # the T3 stand-in, answering on its /t1/v1 path
    yield a, a_base, b, b_base
    for s in (a, b):
        s.shutdown()
        s.server_close()


@pytest.fixture
def clean(mocks):
    a, _, b, _ = mocks
    for s in (a, b):
        s.state.reset()
    return a, b


@pytest.fixture(scope="class")
def gw(mocks):
    """Client limit 8 per minute; 2 s timeouts so a hang costs 2 s instead of 20. The per-minute upstream cap is lifted:
    this class sends more than 15 requests in a minute, and without the lift the quota guard (correctly) routes to T3."""
    _, a_base, _, b_base = mocks
    g = Gateway(a_base + "/t1/v1", a_base + "/t2/v1", b_base + "/t1/v1", CLIENT_RPM="8", UPSTREAM_RPM_CAP="1000",
                T1_TIMEOUT_S="2", T2_TIMEOUT_S="2", T3_TIMEOUT_S="2")
    yield g
    g.stop()


@pytest.fixture(scope="class")
def gw_down(mocks):
    """T1 and T2 refuse connections (X4). The breaker stays open for the whole test (BREAKER_S=600)."""
    _, _, _, b_base = mocks
    dead = f"http://127.0.0.1:{free_port()}/v1"
    g = Gateway(dead, dead, b_base + "/t1/v1", BREAKER_S="600", T3_TIMEOUT_S="2")
    yield g
    g.stop()


@pytest.fixture(scope="class")
def gw_cap(mocks):
    """A daily cap of 3 upstream calls (X7)."""
    _, a_base, _, b_base = mocks
    g = Gateway(a_base + "/t1/v1", a_base + "/t2/v1", b_base + "/t1/v1", UPSTREAM_DAILY_CAP="3")
    yield g
    g.stop()


# --- S3: what the hooks can do ---------------------------------------------------------------------------------
class TestHooksAndGuards:

    def test_health_never_calls_the_cloud_models(self, gw, clean):
        a, _ = clean  # /health bypasses the hooks: a call it makes is neither counted nor logged (NFR-2)
        req = urllib.request.Request(gw.url + "/health", headers={"Authorization": f"Bearer {gw.key}"})
        urllib.request.urlopen(req, timeout=60).read()
        assert a.state.stats()["t1"]["total"] == 0 and a.state.stats()["t2"]["total"] == 0

    def test_healthy_request(self, gw, clean):
        a, b = clean
        status, h, body = gw.chat(headers={"x-client-id": "t-healthy", "x-run-id": "it-run", "x-scenario": "healthy"})
        assert status == 200 and body["choices"][0]["message"]["content"] == "ok"
        rid = h["x-gateway-request-id"]
        assert h["x-gateway-tier"] == "T1" and h["x-gateway-failover-reason"] == ""
        assert a.state.stats()["t1"]["ok"] == 1 and a.state.stats()["t2"]["total"] == 0 and b.state.stats()["t1"]["total"] == 0

        sent = a.state.captured()[0]  # what the gateway really put on the upstream request
        assert sent["cf_aig"]["cf-aig-max-attempts"] == "1" and sent["cf_aig"]["cf-aig-collect-log-payload"] == "false"
        assert {"authorization", "cf-aig-authorization"} <= set(sent["header_names"])
        assert json.loads(sent["cf_aig"]["cf-aig-metadata"]) == {"run_id": "it-run", "scenario": "healthy", "request_id": rid}
        assert "cf-aig-skip-cache" not in sent["cf_aig"] and sent["body"]["max_tokens"] == 16

        row = gw.row(rid)
        assert (row["mode"], row["http_status"], row["success"], row["tier_served"]) == ("mock", 200, 1, "T1")
        assert (row["attempt_count"], row["upstream_calls"], row["first_attempt_ok"], row["routed_around"]) == (1, 1, 1, 0)
        assert (row["run_id"], row["scenario"], row["client_id"]) == ("it-run", "healthy", "t-healthy")
        assert row["cost_hyp_usd"] > 0 and row["cost_actual_usd"] == 0 and row["quota_used_after"] >= 1
        assert row["breaker_state"] == "path=closed,account=closed" and len(row["prompt_hash"]) == 64
        assert "hello there" not in json.dumps(row)  # NFR-3: the row holds a hash, never the prompt


    def test_default_client_id_is_a_hash_of_the_key_never_the_key(self, gw, clean):
        # LiteLLM strips Authorization from the headers a hook can see, so the id comes from the key object
        _, h, _ = gw.chat()
        row = gw.row(h["x-gateway-request-id"])
        assert len(row["client_id"]) == 12 and row["client_id"] != "e3b0c44298fc"  # not the hash of an empty string
        assert gw.key not in json.dumps(row) and all(c in "0123456789abcdef" for c in row["client_id"])

    def test_skip_cache_header_becomes_cloudflare_header(self, gw, clean):
        a, _ = clean
        status, _, _ = gw.chat(headers={"x-client-id": "t-skip", "x-gateway-skip-cache": "true"})
        assert status == 200 and a.state.captured()[0]["cf_aig"]["cf-aig-skip-cache"] == "true"


    def test_invalid_requests_are_rejected_before_any_upstream_call(self, gw, clean):
        a, b = clean
        bad = [
            {**BODY, "model": "nope"},
            {**BODY, "model": "gateway-t3"},  # a tier name is not a model a client may ask for
            {**BODY, "stream": True},
            {**BODY, "messages": []},
            {**BODY, "max_tokens": -5},
        ]
        for payload in bad:
            status, h, body = gw.chat(payload, headers={"x-client-id": "t-invalid"})
            assert status == 400, payload
            inner = body["error"]["provider_specific_fields"]["error"]  # LiteLLM wraps our error (spike S3)
            assert inner["type"] == "invalid_request" and inner["request_id"] == h["x-gateway-request-id"]
            row = gw.row(h["x-gateway-request-id"])
            assert (row["http_status"], row["success"], row["error_class"], row["attempt_count"], row["tier_served"]) == (400, 0, "caller", 0, None)
            assert row["intentional_reject"] == 0
        assert a.state.stats()["t1"]["total"] == 0 and a.state.stats()["t2"]["total"] == 0 and b.state.stats()["t1"]["total"] == 0


    def test_max_tokens_is_clamped_to_the_ceiling(self, gw, clean):
        a, _ = clean
        gw.chat({**BODY, "max_tokens": 99999}, headers={"x-client-id": "t-clamp"})
        gw.chat({k: v for k, v in BODY.items() if k != "max_tokens"}, headers={"x-client-id": "t-clamp"})
        assert [c["body"]["max_tokens"] for c in a.state.captured()] == [256, 256]


    def test_master_key_is_required(self, gw):
        for key in (None, "sk-wrong"):
            status, _, _ = gw.chat(headers={"x-client-id": "t-auth"}, key=key)
            assert status == 401


    def test_gateway_listens_on_loopback_only(self, gw):
        ip = socket.gethostbyname(socket.gethostname())
        if ip.startswith("127."):
            pytest.skip("this machine has no address other than loopback")
        with pytest.raises(OSError):
            socket.create_connection((ip, gw.port), timeout=3).close()


    def test_client_rate_limit_returns_429_with_retry_after(self, gw, clean):
        a, _ = clean
        for _ in range(8):
            assert gw.chat(headers={"x-client-id": "t-limit"})[0] == 200
        status, h, body = gw.chat(headers={"x-client-id": "t-limit"})
        assert status == 429 and 1 <= int(h["retry-after"]) <= 60
        assert body["error"]["provider_specific_fields"]["error"]["type"] == "rate_limited"
        row = gw.row(h["x-gateway-request-id"])
        assert (row["intentional_reject"], row["error_class"], row["http_status"], row["attempt_count"]) == (1, "rate_limited", 429, 0)
        assert a.state.stats()["t1"]["total"] == 8  # the rejected request never went upstream
        assert gw.chat(headers={"x-client-id": "t-other"})[0] == 200  # another client is not affected


    # --- S4 and X2: faults on T1 or T2 --------------------------------------------------------------------------------

    def test_x2_model_error_fails_over_to_t2_with_exactly_one_attempt_each(self, gw, clean):
        a, _ = clean
        a.state.set_fault("t1", "500", None)
        status, h, _ = gw.chat(headers={"x-client-id": "t-x2"})
        assert status == 200 and h["x-gateway-tier"] == "T2" and h["x-gateway-failover-reason"] == "error_500"
        assert a.state.stats()["t1"]["total"] == 1 and a.state.stats()["t2"]["total"] == 1  # num_retries 0, no hidden retry
        assert [c["body"].get("reasoning") for c in a.state.captured()] == [None, {"enabled": False}]  # T2 reasoning off
        row = gw.row(h["x-gateway-request-id"])
        attempts = json.loads(row["attempts_json"])
        assert [(x["tier"], x["outcome"]) for x in attempts] == [("T1", "error_500"), ("T2", "ok")]
        assert (row["tier_served"], row["first_attempt_ok"], row["upstream_calls"], row["success"]) == ("T2", 0, 1, 1)  # the 500 is not counted (A10)
        assert row["failover_ms"] is not None and 0 <= row["failover_ms"] <= row["total_ms"]
        assert row["breaker_state"] == "path=closed,account=closed"  # one model-level failure opens nothing


    def test_x2_timeout_fails_over_after_the_timeout(self, gw, clean):
        a, _ = clean
        a.state.set_fault("t1", "hang", None)
        started = time.monotonic()
        status, h, _ = gw.chat(headers={"x-client-id": "t-hang"})
        took = time.monotonic() - started
        assert status == 200 and h["x-gateway-tier"] == "T2" and h["x-gateway-failover-reason"] == "error_timeout"
        assert 1.5 <= took < 10  # T1_TIMEOUT_S is 2, so the env string reached LiteLLM as a number
        row = gw.row(h["x-gateway-request-id"])
        assert row["upstream_calls"] == 1  # the hung call got no response, so it does not count (TRD 6)
        assert row["failover_ms"] >= 1500


    def test_malformed_body_is_a_failure_and_fails_over(self, gw, clean):
        a, _ = clean
        a.state.set_fault("t1", "malformed", None)
        status, h, _ = gw.chat(headers={"x-client-id": "t-malformed"})
        assert status == 200 and h["x-gateway-tier"] == "T2" and h["x-gateway-failover-reason"] == "error_200"


    def test_empty_content_is_served_but_is_not_an_slo_success(self, gw, clean):
        a, _ = clean
        a.state.set_fault("t1", "empty", None)
        status, h, _ = gw.chat(headers={"x-client-id": "t-empty"})
        assert status == 200 and h["x-gateway-tier"] == "T1" and a.state.stats()["t2"]["total"] == 0
        row = gw.row(h["x-gateway-request-id"])
        assert (row["success"], row["error_class"], row["tier_served"]) == (0, "model", "T1")


# --- X4 and FR-4: the cloud path is down -----------------------------------------------------------------------------
class TestCloudPathDown:


    def test_x4_refused_path_opens_the_breaker_and_later_requests_skip_the_cloud(self, gw_down, clean):
        _, b = clean
        status, h, _ = gw_down.chat(headers={"x-client-id": "t-x4"})
        assert status == 200 and h["x-gateway-tier"] == "T3" and h["x-gateway-failover-reason"] == "error_connect"
        first = gw_down.row(h["x-gateway-request-id"])
        assert [(x["tier"], x["outcome"], x["reached_network"]) for x in json.loads(first["attempts_json"])] == [
            ("T1", "error_connect", 0), ("T2", "error_connect", 0), ("T3", "ok", 1)]
        assert first["upstream_calls"] == 0 and gw_down.quota_calls() == 0  # nothing reached OpenRouter, so no quota
        assert first["breaker_state"].startswith("path=open")

        started = time.monotonic()
        status, h, _ = gw_down.chat(headers={"x-client-id": "t-x4"})
        second = gw_down.row(h["x-gateway-request-id"])
        assert status == 200 and h["x-gateway-tier"] == "T3" and time.monotonic() - started < 3
        assert (second["routed_around"], second["route_reason"], second["attempt_count"], second["first_attempt_ok"]) == (1, "breaker_path", 1, None)
        assert second["failover_reason"] is None and second["total_ms"] < first["total_ms"]
        assert b.state.stats()["t1"]["total"] == 2


    def test_all_tiers_failing_returns_a_clean_502_or_504(self, gw_down, clean):
        _, b = clean
        b.state.set_fault("t1", "503", None)  # the breaker is already open, so only T3 is tried
        status, h, body = gw_down.chat(headers={"x-client-id": "t-502"})
        inner = body["error"]["provider_specific_fields"]["error"]
        assert status == 502 and inner["type"] == "gateway_unavailable" and inner["request_id"] == h["x-gateway-request-id"]
        row = gw_down.row(h["x-gateway-request-id"])
        assert (row["http_status"], row["success"], row["tier_served"], row["error_class"]) == (502, 0, None, "local")

        b.state.set_fault("t1", "hang", None)  # T3_TIMEOUT_S is 2
        status, h, body = gw_down.chat(headers={"x-client-id": "t-504"})
        assert status == 504 and body["error"]["provider_specific_fields"]["error"]["type"] == "gateway_timeout"
        assert gw_down.row(h["x-gateway-request-id"])["http_status"] == 504


# --- X7: the daily quota guard ----------------------------------------------------------------------------------------
class TestQuotaCap:


    def test_x7_quota_cap_routes_to_t3_and_sends_nothing_upstream(self, gw_cap, clean):
        a, b = clean
        for n in (1, 2, 3):
            status, h, _ = gw_cap.chat(headers={"x-client-id": "t-x7"})
            assert status == 200 and h["x-gateway-tier"] == "T1"
            assert gw_cap.row(h["x-gateway-request-id"])["quota_used_after"] == n
        assert gw_cap.quota_calls() == 3
        for _ in range(2):
            status, h, _ = gw_cap.chat(headers={"x-client-id": "t-x7"})
            row = gw_cap.row(h["x-gateway-request-id"])
            assert status == 200 and h["x-gateway-tier"] == "T3"
            assert (row["routed_around"], row["route_reason"], row["upstream_calls"], row["attempt_count"]) == (1, "quota_cap", 0, 1)
        assert a.state.stats()["t1"]["total"] == 3 and a.state.stats()["t2"]["total"] == 0  # nothing after the cap
        assert b.state.stats()["t1"]["total"] == 2
        assert gw_cap.quota_calls() == 3
