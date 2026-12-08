r"""Request client for the gateway (Milestone 5): one request or a paced stream, one JSON line per request.

Standard library only. It talks to 127.0.0.1 only, sends the master key as a Bearer token, and never writes the key or
any prompt text to its output: a prompt is identified by its id in prompts.jsonl.

  .\.venv\Scripts\python.exe harness\client.py --mode mock --run-id m5-001 --n 3
  .\.venv\Scripts\python.exe harness\client.py --mode real --run-id r-001 --n 1
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "gateway"))
from gateway_core import utc_now_iso  # noqa: E402  (standard-library-only module; one UTC format for the whole repo)

PROMPTS = Path(__file__).with_name("prompts.jsonl")
HOST = "127.0.0.1"  # the master key is only ever sent to this machine
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")  # the launcher's rule for -RunId
KEY_NAME = "LITELLM_MASTER_KEY"
REAL_MAX_PER_MIN = 8  # TRD 10: below Cloudflare's 15 per minute and the client limit of 30
TIMING_HEADERS = {"x-litellm-response-duration-ms": "litellm_ms", "x-litellm-overhead-duration-ms": "overhead_ms"}


def nonce(run_id: str) -> str:
    """Derived from the run id only: repeats inside a run share it (cache HITs), another run never does (TRD 10, X9)."""
    return hashlib.sha256(run_id.encode()).hexdigest()[:8]


def load_prompts(path: Path = PROMPTS) -> list[dict]:
    prompts: list[dict] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        item = json.loads(line)
        if not (isinstance(item.get("id"), str) and isinstance(item.get("text"), str) and item["id"] and item["text"]):
            raise ValueError(f"{path.name} line {n}: needs a non-empty string id and text")
        if any(p["id"] == item["id"] for p in prompts):
            raise ValueError(f"{path.name} line {n}: duplicate id {item['id']}")
        prompts.append(item)
    if not prompts:
        raise ValueError(f"{path.name} has no prompts")
    return prompts


def build_request(port: int, key: str, prompt: dict, run_id: str, scenario: str, client_id: str,
                  model: str = "gateway-default", max_tokens: int = 64, skip_cache: bool = False,
                  extra_body: Optional[dict] = None) -> tuple[str, dict, bytes]:
    """(url, headers, body) of one non-streaming chat request. `extra_body` fields are added last (L3 sends disable_fallbacks)."""
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}",
               "x-run-id": run_id, "x-scenario": scenario, "x-client-id": client_id}
    if skip_cache:
        headers["x-gateway-skip-cache"] = "true"
    body = {"model": model, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": f"{prompt['text']} (ref {nonce(run_id)})"}]}
    body.update(extra_body or {})
    return f"http://{HOST}:{port}/v1/chat/completions", headers, json.dumps(body).encode()


def _int(value: object) -> Optional[int]:
    """A header such as '123.456' as a whole number; None when absent or not a number."""
    try:
        return round(float(value))
    except (TypeError, ValueError):
        return None


def parse_response(status: Optional[int], headers: dict, raw: bytes) -> dict:
    """The fields kept from one response. Header names are lower-cased; the body is read only for sizes and the error type."""
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    out = {
        "status": status,
        "request_id": headers.get("x-gateway-request-id"),
        "tier": headers.get("x-gateway-tier"),
        "failover_reason": headers.get("x-gateway-failover-reason") or None,
        "retry_after_s": _int(headers.get("retry-after")),
    }
    for header, field in TIMING_HEADERS.items():
        out[field] = _int(headers.get(header))
    choices = body.get("choices")
    message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    out["content_chars"] = len(content) if isinstance(content, str) else None
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    out["completion_tokens"] = usage.get("completion_tokens") if isinstance(usage.get("completion_tokens"), int) else None
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    extra = err.get("provider_specific_fields") if isinstance(err.get("provider_specific_fields"), dict) else {}
    ours = extra.get("error") if isinstance(extra.get("error"), dict) else {}
    out["error_type"] = ours.get("type") or err.get("type") or None  # A1: our type sits under provider_specific_fields.error
    return out


def send(port: int, key: str, prompt: dict, run_id: str, scenario: str, client_id: str, timeout_s: float = 120.0,
         **options) -> dict:
    """One request; never raises. A transport failure has status None and the exception's class name as error_type."""
    url, headers, body = build_request(port, key, prompt, run_id, scenario, client_id, **options)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers, method="POST"), timeout=timeout_s) as r:
            status, rh, raw = r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        status, rh, raw = e.code, e.headers, e.read()
    except Exception as e:  # refused connection, timeout, reset
        return {"status": None, "ms": round((time.perf_counter() - started) * 1000), "error_type": type(e).__name__}
    parsed = parse_response(status, {k.lower(): v for k, v in rh.items()}, raw)
    return {"ms": round((time.perf_counter() - started) * 1000), **parsed}


class Pacer:
    """Holds request starts at least 60/per_min seconds apart. Clock and sleep are injectable for tests."""

    def __init__(self, per_min: Optional[float], clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.gap = 60.0 / per_min if per_min else 0.0
        self.clock, self.sleep = clock, sleep
        self.next_at = 0.0

    def wait(self) -> None:
        now = self.clock()
        if now < self.next_at:
            self.sleep(self.next_at - now)
            now = self.next_at
        self.next_at = now + self.gap


def master_key(mode: str, run_id: str, env: Optional[dict] = None, env_file: Optional[Path] = None) -> str:
    """Mock: the launcher's throwaway key. Real: LITELLM_MASTER_KEY from the environment, else from .env. Never printed."""
    if mode == "mock":
        return f"sk-mock-{run_id}"
    key = (env if env is not None else os.environ).get(KEY_NAME, "")
    path = env_file if env_file is not None else ROOT / ".env"
    if not key and path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, _, value = line.strip().partition("=")
            if name.strip() == KEY_NAME:
                key = value.split(" #")[0].strip().strip("\"'")
    if not key:
        raise SystemExit(f"{KEY_NAME} is not set in the environment or in .env.")
    return key


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Send requests to the gateway on 127.0.0.1 and print one JSON line each.")
    p.add_argument("--mode", required=True, choices=("mock", "real"), help="mock derives the key sk-mock-<run-id>; real reads LITELLM_MASTER_KEY")
    p.add_argument("--run-id", required=True, help="the id the gateway was started with; tags every row (x-run-id)")
    p.add_argument("--scenario", default="adhoc", help="x-scenario tag, for example X9")
    p.add_argument("--client-id", default="harness", help="x-client-id, the rate-limit key (C1)")
    p.add_argument("--n", type=int, default=1, help="number of requests; prompts are used in file order, cycling")
    p.add_argument("--start", type=int, default=0, help="index of the first prompt")
    p.add_argument("--pace", type=float, default=None, help=f"requests per minute; real mode defaults to and may not exceed {REAL_MAX_PER_MIN}")
    p.add_argument("--max-tokens", type=int, default=64)
    p.add_argument("--skip-cache", action="store_true", help="send x-gateway-skip-cache: true")
    p.add_argument("--port", type=int, default=4000)
    p.add_argument("--timeout", type=float, default=120.0, help="seconds to wait for one response")
    p.add_argument("--prompts", type=Path, default=PROMPTS)
    p.add_argument("--out", type=Path, help="also append the JSON lines to this file")
    a = p.parse_args(argv)
    if not RUN_ID_RE.fullmatch(a.run_id):
        p.error("--run-id must be 1 to 40 letters, digits, '_' or '-' (the launcher's rule)")
    if a.n < 1 or a.start < 0 or a.max_tokens < 1:
        p.error("--n and --max-tokens must be at least 1 and --start at least 0")
    if a.mode == "real":
        a.pace = a.pace or REAL_MAX_PER_MIN
        if a.pace > REAL_MAX_PER_MIN:
            p.error(f"real mode is paced at {REAL_MAX_PER_MIN} requests per minute at most (TRD 10)")
    return a


def main(argv: Optional[list[str]] = None) -> int:
    a = parse_args(argv)
    prompts = load_prompts(a.prompts)
    key = master_key(a.mode, a.run_id)
    pacer = Pacer(a.pace)
    sink = a.out.open("a", encoding="utf-8") if a.out else None
    failed = 0
    try:
        for i in range(a.n):
            index = (a.start + i) % len(prompts)
            pacer.wait()
            result = send(a.port, key, prompts[index], a.run_id, a.scenario, a.client_id, a.timeout,
                          max_tokens=a.max_tokens, skip_cache=a.skip_cache)
            record = {"ts": utc_now_iso(), "mode": a.mode, "run_id": a.run_id, "scenario": a.scenario,
                      "client_id": a.client_id, "prompt_id": prompts[index]["id"], **result}
            line = json.dumps(record)
            print(line, flush=True)
            if sink:
                sink.write(line + "\n")
            failed += result["status"] != 200
    finally:
        if sink:
            sink.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
