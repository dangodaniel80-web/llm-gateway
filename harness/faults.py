r"""Process control for the chaos and load harness (Milestone 7): the mock upstream, the gateway, the RAM guard, run.json.

Standard library only. Every process is started on a free loopback port and stopped with taskkill on its whole tree, because a
Windows stop is a hard kill. Nothing here edits .env, sets GATEWAY_MODE or GATEWAY_DB, or touches data/real.db: the launcher
derives them.
"""
import ctypes
import hashlib
import json
import os
import platform
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "scripts" / "run_gateway.ps1"
MIN_FREE_MB = 512  # NFR-4 (amended, M7 C9): abort a run if available RAM falls below 512 MB

# TRD 10: mock runs set the four guards high enough never to trip; only the scenario that tests a guard lowers that one.
GUARDS_OFF = {"CLIENT_RPM": "100000", "UPSTREAM_RPM_CAP": "100000", "UPSTREAM_DAILY_CAP": "100000", "BUDGET_USD_DAILY": "100000"}
# Plugin and model variables a scenario may set. Whatever the calling shell holds for them is dropped, so a stray value in
# the user's shell cannot change a run; the launcher then fills the rest from .env.example.
SCENARIO_VARS = ("CLIENT_RPM", "UPSTREAM_RPM_CAP", "UPSTREAM_DAILY_CAP", "BUDGET_USD_DAILY", "MAX_TOKENS_CEILING", "BREAKER_S",
                 "T1_TIMEOUT_S", "T2_TIMEOUT_S", "T3_TIMEOUT_S", "T1_MODEL", "T2_MODEL", "T3_MODEL", "T3_API_BASE")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stop_tree(proc: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)


def ollama_down(base: Optional[str] = None) -> bool:
    """True when nothing accepts a connection at T3's address (X6 runs only then). Default: T3_API_BASE of .env.example."""
    from urllib.parse import urlparse
    u = urlparse(base or env_example()["T3_API_BASE"])
    try:
        socket.create_connection((u.hostname, u.port or 80), timeout=2).close()
    except OSError:
        return True
    return False


# --- RAM (NFR-4) ---------------------------------------------------------------------------------------------------

class _MemoryStatus(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def memory_mb() -> tuple[int, int]:
    """(available, total) physical memory in MB. Available includes the standby cache, like `\\Memory\\Available MBytes`
    (spike F1: FreePhysicalMemory leaves the cache out and would read far too low)."""
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(_MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("GlobalMemoryStatusEx failed")
    return status.ullAvailPhys // 2**20, status.ullTotalPhys // 2**20


class RamWatch:
    """Samples available RAM in a thread; `tripped` is set the first time it falls below `floor_mb`. `min_mb` is the lowest seen."""

    def __init__(self, floor_mb: int = MIN_FREE_MB, every_s: float = 0.5, reader: Callable[[], int] = lambda: memory_mb()[0]) -> None:
        self.floor_mb, self.every_s, self._reader = floor_mb, every_s, reader
        self.tripped = threading.Event()
        self.min_mb: Optional[int] = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="ram-watch", daemon=True)

    def sample(self) -> None:
        free = self._reader()
        if self.min_mb is None or free < self.min_mb:
            self.min_mb = free
        if free < self.floor_mb:
            self.tripped.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.sample()
            self._stop.wait(self.every_s)

    def start(self) -> "RamWatch":
        self.sample()  # a run that starts below the floor is already tripped
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(2)


# --- Processes -----------------------------------------------------------------------------------------------------

def _get_json(url: str, timeout: float = 2.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


class MockUpstream:
    """mock_upstream/server.py in its own process, on a free port. T1 and T2 are the paths /t1/v1 and /t2/v1."""

    def __init__(self, seed: int = 1, hang_s: float = 120.0) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "mock_upstream" / "server.py"), "--port", str(self.port), "--seed", str(seed), "--hang-s", str(hang_s)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=ROOT)
        deadline = time.time() + 15
        while True:
            try:
                self.stats()
                return
            except OSError:
                if self.proc.poll() is not None or time.time() > deadline:
                    self.stop()
                    raise RuntimeError("mock upstream did not start")
                time.sleep(0.2)

    def base(self, tier: str) -> str:
        return f"{self.url}/{tier}/v1"

    def _post(self, path: str, body: Optional[dict] = None) -> None:
        req = urllib.request.Request(self.url + path, json.dumps(body or {}).encode(), {"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=5).read()

    def set_fault(self, tier: str, mode: str, p: Optional[float] = None) -> None:
        self._post("/__admin/fault", {"tier": tier, "mode": mode, **({"p": p} if p is not None else {})})

    def reset(self) -> None:
        self._post("/__admin/reset")

    def stats(self) -> dict:
        return _get_json(self.url + "/__admin/stats")

    def stop(self) -> None:
        stop_tree(self.proc)


class Gateway:
    """The launcher, run exactly as a user runs it, on a free port. `env` holds the scenario's overrides on top of GUARDS_OFF."""

    def __init__(self, mode: str, run_id: str, t1_base: Optional[str] = None, t2_base: Optional[str] = None,
                 env: Optional[dict] = None, extra_args: tuple[str, ...] = (), port: Optional[int] = None) -> None:
        self.mode, self.run_id, self.port = mode, run_id, port or free_port()  # A1 needs 4000, where the monitoring probes
        self.url = f"http://127.0.0.1:{self.port}"
        self.db = ROOT / "data" / ("real.db" if mode == "real" else f"mock-{run_id}.db")
        self.env = {**(GUARDS_OFF if mode == "mock" else {}), **(env or {})}
        child = {k: v for k, v in os.environ.items() if k not in SCENARIO_VARS}
        child.update(self.env)
        args = ["powershell", "-NoProfile", "-File", str(LAUNCHER), "-Mode", mode, "-Port", str(self.port), *extra_args]
        if mode == "mock":
            args += ["-RunId", run_id, "-T1Base", t1_base, "-T2Base", t2_base]
        elif run_id:
            args += ["-RunId", run_id]
        self._log = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(args, env=child, cwd=ROOT, stdout=self._log, stderr=subprocess.STDOUT)
        self._wait_ready()

    def tail(self) -> str:
        self._log.seek(0)
        return self._log.read().decode("utf-8", "replace")[-2500:]

    def _wait_ready(self, limit_s: float = 170.0) -> None:
        deadline = time.time() + limit_s
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"gateway exited with {self.proc.returncode}:\n{self.tail()}")
            try:
                urllib.request.urlopen(self.url + "/health/liveliness", timeout=2).read()
                return
            except OSError:
                time.sleep(1)
        self.stop()
        raise RuntimeError(f"gateway not ready after {limit_s:.0f} s:\n{self.tail()}")

    def stop(self) -> None:
        stop_tree(self.proc)
        self._log.close()


def count_rows(db: Path, run_id: str) -> int:
    try:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return 0
    try:
        return conn.execute("SELECT COUNT(*) FROM requests WHERE run_id = ?", (run_id,)).fetchone()[0]
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def wait_for_rows(db: Path, run_id: str, expected: int, timeout_s: float = 10.0) -> int:
    """Architecture 7: before the gateway is stopped, the log must hold every request sent. Returns the count seen."""
    deadline = time.time() + timeout_s
    while True:
        seen = count_rows(db, run_id)
        if seen >= expected or time.time() > deadline:
            return seen
        time.sleep(0.2)


def quota_calls(db: Path, day: Optional[str] = None) -> int:
    """upstream_calls from quota_state, read-only: one UTC day, or the sum of all days (a fresh mock database has one)."""
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        sql, args = ("SELECT SUM(upstream_calls) FROM quota_state WHERE day_utc = ?", (day,)) if day else ("SELECT SUM(upstream_calls) FROM quota_state", ())
        return conn.execute(sql, args).fetchone()[0] or 0
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


# --- Run descriptions ----------------------------------------------------------------------------------------------

def next_run_id(prefix: str, root: Path = ROOT) -> str:
    """prefix-NNN, one above the highest number already used in data/ or results/ (an id is never reused: the launcher
    refuses an existing mock database, and a results folder is never overwritten)."""
    pat = re.compile(rf"^(?:mock-)?{re.escape(prefix)}-(\d{{3}})(?:\.db.*)?$")
    taken = [int(m.group(1)) for d in ("data", "results") if (root / d).is_dir() for p in (root / d).iterdir() if (m := pat.match(p.name))]
    return f"{prefix}-{max(taken, default=0) + 1:03d}"


def config_hash(overrides: dict, config: Path = ROOT / "gateway" / "config.yaml") -> str:
    """SHA-256 over the gateway config file and the environment overrides of the run (sorted), 12 hex digits."""
    h = hashlib.sha256(config.read_bytes())
    h.update(json.dumps(overrides, sort_keys=True).encode())
    return h.hexdigest()[:12]


def git_state() -> dict:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return {"commit": git("rev-parse", "HEAD") or None, "dirty": bool(git("status", "--porcelain"))}


def env_example(path: Path = ROOT / ".env.example") -> dict:
    """The non-secret defaults of .env.example (the launcher's own source), as strings. Placeholders are empty."""
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and not name.startswith("#"):
            out[name.strip()] = value.split(" #")[0].strip()
    return out


def pinned_models(defaults: Optional[dict] = None) -> dict:
    """T1/T2/T3 model names from .env.example. A run's overrides are recorded separately."""
    defaults = defaults or env_example()
    return {k: defaults[k] for k in ("T1_MODEL", "T2_MODEL", "T3_MODEL")}


def litellm_version() -> Optional[str]:
    try:
        from importlib.metadata import version
        return version("litellm")
    except Exception:
        return None


def describe_machine() -> dict:
    available, total = memory_mb()
    return {"python": platform.python_version(), "os": platform.platform(), "litellm": litellm_version(),
            "ram_total_mb": total, "ram_available_at_start_mb": available}
