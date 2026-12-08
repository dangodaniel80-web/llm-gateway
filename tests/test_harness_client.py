"""harness/client.py: request building, response and timing parsing, pacing, key handling, and one round trip to a fake gateway."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import client as hc

PROMPT = {"id": "p01", "text": "Explain in one sentence why the sky looks blue."}
GOOD_BODY = {"choices": [{"message": {"content": "Rayleigh scattering."}}], "usage": {"completion_tokens": 3}}


# --- Request building ---------------------------------------------------------------------------------------

def test_build_request_has_the_headers_and_body_the_gateway_expects():
    url, headers, body = hc.build_request(4000, "sk-test", PROMPT, "run-1", "X9", "cli-1", max_tokens=32)
    assert url == "http://127.0.0.1:4000/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-test"
    assert (headers["x-run-id"], headers["x-scenario"], headers["x-client-id"]) == ("run-1", "X9", "cli-1")
    assert "x-gateway-skip-cache" not in headers
    parsed = json.loads(body)
    assert (parsed["model"], parsed["max_tokens"]) == ("gateway-default", 32)
    assert parsed["messages"][0]["content"].startswith(PROMPT["text"])
    assert "stream" not in parsed


def test_skip_cache_flag_becomes_the_gateway_header():
    _, headers, _ = hc.build_request(4000, "k", PROMPT, "r", "s", "c", skip_cache=True)
    assert headers["x-gateway-skip-cache"] == "true"


def test_extra_body_fields_are_added_and_default_to_none():
    body = lambda **kw: json.loads(hc.build_request(4000, "k", PROMPT, "r", "s", "c", **kw)[2])
    assert "disable_fallbacks" not in body()
    assert body(extra_body={"disable_fallbacks": True})["disable_fallbacks"] is True
    assert body(extra_body={"disable_fallbacks": True})["messages"] == body()["messages"]  # the prompt is untouched


def test_nonce_is_stable_inside_a_run_and_differs_between_runs():
    body = lambda run: json.loads(hc.build_request(4000, "k", PROMPT, run, "s", "c")[2])["messages"][0]["content"]
    assert body("run-1") == body("run-1")  # repeats of one prompt share the text, so they can be cache HITs
    assert body("run-1") != body("run-2")  # another run's cache entries cannot turn a MISS into a HIT


# --- Response and timing parsing ------------------------------------------------------------------------------

def test_parse_response_reads_headers_timings_and_sizes():
    headers = {"x-gateway-request-id": "abc", "x-gateway-tier": "T2", "x-gateway-failover-reason": "error_503",
               "x-litellm-response-duration-ms": "1234.56", "x-litellm-overhead-duration-ms": "7.2"}
    out = hc.parse_response(200, headers, json.dumps(GOOD_BODY).encode())
    assert (out["request_id"], out["tier"], out["failover_reason"]) == ("abc", "T2", "error_503")
    assert (out["litellm_ms"], out["overhead_ms"]) == (1235, 7)
    assert (out["content_chars"], out["completion_tokens"], out["error_type"]) == (len("Rayleigh scattering."), 3, None)


def test_parse_response_empty_failover_reason_and_missing_timings_are_none():
    out = hc.parse_response(200, {"x-gateway-failover-reason": "", "x-litellm-response-duration-ms": "n/a"}, json.dumps(GOOD_BODY).encode())
    assert (out["failover_reason"], out["litellm_ms"], out["overhead_ms"], out["retry_after_s"]) == (None, None, None, None)


def test_parse_response_takes_our_error_type_from_the_litellm_wrapper():
    wrapped = {"error": {"message": "m", "type": "None", "provider_specific_fields": {"error": {"type": "gateway_unavailable", "request_id": "r"}}}}
    out = hc.parse_response(502, {}, json.dumps(wrapped).encode())
    assert (out["status"], out["error_type"], out["content_chars"]) == (502, "gateway_unavailable", None)
    plain = hc.parse_response(429, {"retry-after": "12"}, json.dumps({"error": {"type": "rate_limited"}}).encode())
    assert (plain["error_type"], plain["retry_after_s"]) == ("rate_limited", 12)


@pytest.mark.parametrize("raw", [b"", b"not json", b"[1, 2]", b'{"choices": "x", "usage": 5, "error": 7}'])
def test_parse_response_survives_any_body(raw):
    out = hc.parse_response(500, {}, raw)
    assert out["status"] == 500 and out["content_chars"] is None and out["completion_tokens"] is None and out["error_type"] is None


# --- Pacing ---------------------------------------------------------------------------------------------------

def test_pacer_holds_starts_a_minute_over_the_rate_apart():
    now, slept = [100.0], []

    def sleep(s):
        slept.append(round(s, 3))
        now[0] += s

    p = hc.Pacer(8, clock=lambda: now[0], sleep=sleep)
    p.wait()  # the first request goes at once
    now[0] += 2.0  # the request itself took 2 s
    p.wait()
    p.wait()
    assert slept == [5.5, 7.5]  # 60 / 8 = 7.5 s between starts


def test_pacer_without_a_rate_never_sleeps():
    p = hc.Pacer(None, sleep=lambda s: pytest.fail("slept"))
    for _ in range(3):
        p.wait()


# --- Prompts ----------------------------------------------------------------------------------------------------

def test_shipped_prompts_are_valid_unique_and_enough_for_x9():
    prompts = hc.load_prompts()
    assert len(prompts) >= 10 and len({p["id"] for p in prompts}) == len(prompts)


@pytest.mark.parametrize("text,message", [
    ('{"id": "a"}', "line 1"),
    ('{"id": "a", "text": "x"}\n{"id": "a", "text": "y"}', "duplicate id a"),
    ("", "no prompts"),
])
def test_load_prompts_rejects_bad_files(tmp_path, text, message):
    f = tmp_path / "p.jsonl"
    f.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        hc.load_prompts(f)


# --- Arguments and key ------------------------------------------------------------------------------------------

def test_real_mode_is_paced_at_most_eight_per_minute(capsys):
    assert hc.parse_args(["--mode", "real", "--run-id", "r"]).pace == 8
    assert hc.parse_args(["--mode", "real", "--run-id", "r", "--pace", "4"]).pace == 4
    with pytest.raises(SystemExit):
        hc.parse_args(["--mode", "real", "--run-id", "r", "--pace", "9"])
    assert "at most" in capsys.readouterr().err
    assert hc.parse_args(["--mode", "mock", "--run-id", "m"]).pace is None  # mock is not paced


@pytest.mark.parametrize("bad", ["", "has space", "x" * 41, "a\n"])
def test_run_id_follows_the_launcher_rule(bad):
    with pytest.raises(SystemExit):
        hc.parse_args(["--mode", "mock", "--run-id", bad])


def test_master_key_sources(tmp_path):
    assert hc.master_key("mock", "m5-001") == "sk-mock-m5-001"  # the launcher's throwaway
    assert hc.master_key("real", "r", env={"LITELLM_MASTER_KEY": "from-env"}, env_file=tmp_path / "none") == "from-env"
    f = tmp_path / ".env"
    f.write_text("# c\nOTHER=1\nLITELLM_MASTER_KEY = \"from-file\"  # note\n", encoding="utf-8")
    assert hc.master_key("real", "r", env={}, env_file=f) == "from-file"
    with pytest.raises(SystemExit) as e:
        hc.master_key("real", "r", env={}, env_file=tmp_path / "missing")
    assert "LITELLM_MASTER_KEY" in str(e.value)


# --- A round trip to a fake gateway -------------------------------------------------------------------------------

@pytest.fixture
def fake_gateway():
    seen, reply = [], {"status": 200, "headers": {"x-gateway-request-id": "rid-1", "x-gateway-tier": "T1", "x-gateway-failover-reason": ""},
                       "body": GOOD_BODY}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                         "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            raw = json.dumps(reply["body"]).encode()
            self.send_response(reply["status"])
            for k, v in reply["headers"].items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port, seen, reply
    srv.shutdown()
    srv.server_close()


def test_send_round_trip_and_error_statuses(fake_gateway):
    port, seen, reply = fake_gateway
    ok = hc.send(port, "sk-x", PROMPT, "run-1", "smoke", "cli")
    assert (ok["status"], ok["tier"], ok["request_id"], ok["ms"] >= 0) == (200, "T1", "rid-1", True)
    assert seen[0]["path"] == "/v1/chat/completions" and seen[0]["headers"]["authorization"] == "Bearer sk-x"
    assert seen[0]["headers"]["x-run-id"] == "run-1" and seen[0]["body"]["model"] == "gateway-default"
    reply.update(status=429, headers={"Retry-After": "9"}, body={"error": {"type": "rate_limited"}})
    limited = hc.send(port, "sk-x", PROMPT, "run-1", "smoke", "cli")
    assert (limited["status"], limited["retry_after_s"], limited["error_type"]) == (429, 9, "rate_limited")


def test_send_reports_a_refused_connection_instead_of_raising():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now
    out = hc.send(port, "k", PROMPT, "r", "s", "c", timeout_s=3)
    assert out["status"] is None and out["error_type"] == "URLError"


def test_main_prints_one_json_line_per_request_and_never_the_key_or_prompt(fake_gateway, capsys, tmp_path):
    port, seen, _ = fake_gateway
    out_file = tmp_path / "out.jsonl"
    code = hc.main(["--mode", "mock", "--run-id", "t1", "--scenario", "smoke", "--n", "2", "--port", str(port), "--out", str(out_file)])
    printed = capsys.readouterr().out
    lines = [json.loads(l) for l in printed.splitlines()]
    assert code == 0 and len(lines) == 2 and [l["prompt_id"] for l in lines] == ["p01", "p02"]
    assert all(l["mode"] == "mock" and l["run_id"] == "t1" and l["scenario"] == "smoke" and l["status"] == 200 for l in lines)
    assert out_file.read_text(encoding="utf-8") == printed
    assert "sk-mock-t1" not in printed and "sky looks blue" not in printed  # no key, no prompt text in the output
    assert [s["headers"]["authorization"] for s in seen] == ["Bearer sk-mock-t1"] * 2


def test_main_exit_code_is_1_when_a_request_did_not_get_a_200(fake_gateway):
    port, _, reply = fake_gateway
    reply.update(status=502, body={"error": {"type": "gateway_unavailable"}})
    assert hc.main(["--mode", "mock", "--run-id", "t2", "--port", str(port)]) == 1
