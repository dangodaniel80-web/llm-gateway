"""harness/faults.py: the parts that need no process (the RAM guard, run ids, hashes, read-only database helpers)."""
import sqlite3
import sys
from pathlib import Path

import pytest

import faults

SCHEMA = Path(__file__).resolve().parent.parent / "gateway" / "schema.sql"


class Readings:
    def __init__(self, *values):
        self.values = list(values)

    def __call__(self):
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


def test_the_default_floor_is_the_amended_512_mb():
    assert faults.MIN_FREE_MB == 512  # NFR-4 as amended (amendment-m7 C9)


def test_ram_watch_records_the_minimum_and_trips_below_the_floor():
    w = faults.RamWatch(1024, reader=Readings(1800, 1500, 900, 1700))
    for _ in range(2):
        w.sample()
    assert w.min_mb == 1500 and not w.tripped.is_set()
    w.sample()
    assert w.tripped.is_set() and w.min_mb == 900
    w.sample()
    assert w.tripped.is_set() and w.min_mb == 900  # once tripped it stays tripped, and the minimum is kept


def test_ram_watch_that_starts_below_the_floor_is_tripped_at_once():
    w = faults.RamWatch(1024, reader=lambda: 700).start()
    try:
        assert w.tripped.is_set()
    finally:
        w.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="GlobalMemoryStatusEx is Windows only")
def test_memory_reading_is_plausible():
    available, total = faults.memory_mb()
    assert 0 < available <= total


def test_next_run_id_is_one_above_the_highest_used_in_data_or_results(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "results").mkdir()
    assert faults.next_run_id("x7-mock", tmp_path) == "x7-mock-001"
    (tmp_path / "data" / "mock-x7-mock-002.db").touch()
    (tmp_path / "data" / "mock-x7-mock-002.db-wal").touch()
    (tmp_path / "results" / "x7-mock-003").mkdir()
    (tmp_path / "results" / "x8-mock-009").mkdir()  # another scenario: ignored
    (tmp_path / "results" / "x7-mock-extra").mkdir()
    assert faults.next_run_id("x7-mock", tmp_path) == "x7-mock-004"


def test_config_hash_follows_the_config_file_and_the_overrides(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("a: 1\n")
    base = faults.config_hash({"CLIENT_RPM": "5"}, cfg)
    assert base == faults.config_hash({"CLIENT_RPM": "5"}, cfg) and len(base) == 12
    assert faults.config_hash({"CLIENT_RPM": "6"}, cfg) != base
    cfg.write_text("a: 2\n")
    assert faults.config_hash({"CLIENT_RPM": "5"}, cfg) != base


def test_env_example_reads_names_and_values_and_skips_comments_and_placeholders(tmp_path):
    f = tmp_path / ".env.example"
    f.write_text("# Secrets\nOPENROUTER_API_KEY=\nCF_API_TOKEN=   # unused\nT1_TIMEOUT_S=20\nT1_MODEL=openrouter/a/b:free\n# GATEWAY_MODE=x\n\nBREAKER_S=60 # seconds\n")
    got = faults.env_example(f)
    assert got == {"OPENROUTER_API_KEY": "", "CF_API_TOKEN": "", "T1_TIMEOUT_S": "20", "T1_MODEL": "openrouter/a/b:free", "BREAKER_S": "60"}


def test_the_real_env_example_has_what_the_checks_read():
    got = faults.env_example()
    assert {"BREAKER_S", "T1_TIMEOUT_S", "T2_TIMEOUT_S", "T3_TIMEOUT_S"} <= set(got)
    assert set(faults.pinned_models(got)) == {"T1_MODEL", "T2_MODEL", "T3_MODEL"}
    assert not {"OPENROUTER_API_KEY", "LITELLM_MASTER_KEY"} & {k for k, v in faults.pinned_models(got).items()}


def make_db(path, run_id, n, calls=()):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    for i in range(n):
        conn.execute("INSERT INTO requests (request_id, ts_utc, mode, run_id, http_status, success) VALUES (?, '2026-12-07T10:00:00.000Z', 'mock', ?, 200, 1)", (f"r{i}", run_id))
    for day, c in calls:
        conn.execute("INSERT INTO quota_state (day_utc, upstream_calls) VALUES (?, ?)", (day, c))
    conn.commit()
    conn.close()
    return path


def test_wait_for_rows_returns_when_all_rows_are_there_and_gives_up_after_the_timeout(tmp_path):
    db = make_db(tmp_path / "a.db", "r1", 3)
    assert faults.wait_for_rows(db, "r1", 3, timeout_s=2) == 3
    assert faults.wait_for_rows(db, "r1", 5, timeout_s=0.5) == 3  # the caller sees the shortfall
    assert faults.wait_for_rows(tmp_path / "missing.db", "r1", 1, timeout_s=0.3) == 0


def test_quota_calls_sums_all_days_or_reads_one(tmp_path):
    db = make_db(tmp_path / "q.db", "r1", 0, calls=[("2026-12-06", 14), ("2026-12-07", 3)])
    assert faults.quota_calls(db) == 17 and faults.quota_calls(db, "2026-12-07") == 3 and faults.quota_calls(db, "2026-12-08") == 0


def test_the_helpers_open_the_database_read_only(tmp_path):
    db = make_db(tmp_path / "ro.db", "r1", 1)
    before = db.read_bytes()
    faults.count_rows(db, "r1")
    faults.quota_calls(db)
    assert db.read_bytes() == before


def test_ollama_down_is_true_only_when_nothing_listens():
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    base = f"http://127.0.0.1:{srv.getsockname()[1]}"
    try:
        assert faults.ollama_down(base) is False
    finally:
        srv.close()
    assert faults.ollama_down(base) is True  # the same port, now closed


def test_gateway_takes_an_optional_fixed_port():  # the A1 demo runs its gateway on 4000, where the monitoring probes
    import inspect
    assert inspect.signature(faults.Gateway).parameters["port"].default is None
