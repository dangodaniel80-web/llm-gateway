"""Fault-injecting fake OpenRouter for mock-mode runs (architecture section 10). Standard library only.

Chat:   POST /t1/v1/chat/completions and /t2/v1/chat/completions
Admin:  POST /__admin/fault {"tier": "t1", "mode": "503", "p": 1.0}   GET /__admin/stats
        GET /__admin/captured (what arrived: path, header names, cf-aig-* values, body without messages)   POST /__admin/reset
Modes:  ok | 500 | 503 | 401 | 429 | hang | flaky | malformed | empty
`p` is the probability that the fault fires (default 1.0; 0.5 for flaky, which is a 500). A request where the
fault does not fire is answered as `ok`. Faults come from a per-tier seeded generator, so a run is repeatable.
The server binds 127.0.0.1 only, so the admin endpoints are loopback only.
"""
from __future__ import annotations

import argparse
import json
import random
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODES = ("ok", "500", "503", "401", "429", "hang", "flaky", "malformed", "empty")
TIERS = ("t1", "t2")
ERRORS = {
    "500": (500, "Internal Server Error"),
    "503": (503, "Service Unavailable"),
    "401": (401, "No cookie auth credentials found"),
    "429": (429, "Rate limit exceeded"),
}


class MockState:
    def __init__(self, seed: int = 0, hang_s: float = 120.0) -> None:
        self.seed, self.hang_s = seed, hang_s
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Back to the start: every tier ok, counts zero, nothing captured, generators reseeded (NFR-6)."""
        with self._lock:
            self._faults = {t: ("ok", 1.0) for t in TIERS}
            self._rng = {t: random.Random(f"{self.seed}-{t}") for t in TIERS}
            self._counts: dict[str, dict[str, int]] = {t: {"total": 0} for t in TIERS}
            self._ids = 0
            self._captured: deque[dict] = deque(maxlen=200)

    def capture(self, tier: str, path: str, headers, body: object) -> None:
        """Remember what arrived, so tests can see what the gateway sent. Never keeps an Authorization value,
        a cf-aig-authorization value or the message text."""
        cf = {k.lower(): v for k, v in headers.items() if k.lower().startswith("cf-aig-") and k.lower() != "cf-aig-authorization"}
        fields = {k: v for k, v in body.items() if k != "messages"} if isinstance(body, dict) else {}
        messages = body.get("messages") if isinstance(body, dict) else None
        entry = {
            "tier": tier,
            "path": path,
            "header_names": sorted({k.lower() for k in headers.keys()}),
            "cf_aig": cf,
            "body": fields,
            "message_count": len(messages) if isinstance(messages, list) else 0,
        }
        with self._lock:
            self._captured.append(entry)

    def captured(self) -> list[dict]:
        with self._lock:
            return list(self._captured)

    def set_fault(self, tier: str, mode: str, p: float | None) -> None:
        if tier not in TIERS:
            raise ValueError(f"tier must be one of {TIERS}")
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        if p is None:
            p = 0.5 if mode == "flaky" else 1.0
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0.0 <= p <= 1.0:
            raise ValueError("p must be a number from 0 to 1")
        with self._lock:
            self._faults[tier] = (mode, float(p))

    def next_action(self, tier: str) -> str:
        """The mode this request gets: the tier's fault if it fires, else ok. Counted per tier."""
        with self._lock:
            mode, p = self._faults[tier]
            action = "ok" if mode == "ok" or self._rng[tier].random() >= p else ("500" if mode == "flaky" else mode)
            self._counts[tier]["total"] += 1
            self._counts[tier][action] = self._counts[tier].get(action, 0) + 1
            return action

    def next_id(self) -> str:
        with self._lock:
            self._ids += 1
            return f"gen-mock-{self._ids}"

    def stats(self) -> dict:
        with self._lock:
            return {t: dict(c) for t, c in self._counts.items()}


def completion(model: str, messages: list, content: str, request_id: str) -> dict:
    prompt_tokens = sum(len(str(m.get("content", ""))) for m in messages if isinstance(m, dict)) // 4 + 1
    completion_tokens = len(content.split())
    return {
        "id": request_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": prompt_tokens + completion_tokens},
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "mock-openrouter"

    def log_message(self, *args) -> None:  # keep test and harness output quiet
        pass

    @property
    def state(self) -> MockState:
        return self.server.state  # type: ignore[attr-defined]

    def _send(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj: object, headers: dict[str, str] | None = None) -> None:
        self._send(status, json.dumps(obj).encode(), headers)

    def _read_json(self) -> object:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"null")

    def do_GET(self) -> None:
        if self.path == "/__admin/stats":
            self._json(200, self.state.stats())
        elif self.path == "/__admin/captured":
            self._json(200, self.state.captured())
        else:
            self._json(404, {"error": {"message": "not found", "code": 404}})

    def do_POST(self) -> None:
        path = self.path.split("?")[0]
        try:
            body = self._read_json()
        except (ValueError, UnicodeDecodeError):
            return self._json(400, {"error": {"message": "body is not JSON", "code": 400}})
        if path == "/__admin/fault":
            return self._admin_fault(body)
        if path == "/__admin/reset":
            self.state.reset()
            return self._json(200, {"ok": True})
        for tier in TIERS:
            if path == f"/{tier}/v1/chat/completions":
                return self._chat(tier, body)
        self.state.capture("unknown", self.path, self.headers, body)  # a wrong path shows up in tests instead of vanishing
        self._json(404, {"error": {"message": "not found", "code": 404}})

    def _admin_fault(self, body: object) -> None:
        try:
            if not isinstance(body, dict):
                raise ValueError("body must be a JSON object")
            self.state.set_fault(str(body.get("tier")), str(body.get("mode")), body.get("p"))
        except ValueError as e:
            return self._json(400, {"error": {"message": str(e), "code": 400}})
        self._json(200, {"ok": True})

    def _chat(self, tier: str, body: object) -> None:
        self.state.capture(tier, self.path, self.headers, body)
        action = self.state.next_action(tier)
        if action == "hang":
            time.sleep(self.state.hang_s)  # the client's own timeout ends this; no response is ever sent
            return
        if action in ERRORS:
            status, message = ERRORS[action]
            headers = {}
            if action == "429":
                headers = {"X-RateLimit-Limit": "20", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time() * 1000) + 60_000)}
            return self._json(status, {"error": {"message": message, "code": status}}, headers)
        if action == "malformed":
            return self._send(200, b'{"id": "gen-mock", "choices": [{"index": 0, "message": {"role": "assist')
        messages = body.get("messages", []) if isinstance(body, dict) else []
        model = body.get("model", f"mock/{tier}") if isinstance(body, dict) else f"mock/{tier}"
        content = "" if action == "empty" else "ok"
        self._json(200, completion(model, messages, content, self.state.next_id()))


def make_server(port: int = 9100, seed: int = 0, hang_s: float = 120.0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.state = MockState(seed, hang_s)  # type: ignore[attr-defined]
    return server


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=9100)
    ap.add_argument("--seed", type=int, default=0, help="seed of the per-tier fault generators")
    ap.add_argument("--hang-s", type=float, default=120.0, help="how long a 'hang' request is held")
    args = ap.parse_args()
    server = make_server(args.port, args.seed, args.hang_s)
    print(f"mock upstream on 127.0.0.1:{server.server_address[1]} (seed {args.seed})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
