"""scripts/results_table.py: figures are copied from stored runs, modes stay apart, unjudged runs are never results."""
import json
from pathlib import Path

import results_table as rt


def put(root: Path, run_id: str, **files) -> None:
    folder = root / run_id
    folder.mkdir()
    for name, doc in files.items():
        (folder / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")


VERDICT = {"run_id": "x9-real-004", "scenario": "X9", "mode": "real", "n_sent": 40, "n_rows": 40, "passed": True,
           "checks": [{"name": "a", "ok": True, "detail": ""}]}
SUMMARY = {"tier_mix": {"T2": 40}, "slo": {"availability": {"value": 1.0, "n": 40}, "error_rate_before_fallback": {"value": 1.0},
           "error_rate_after_fallback": {"value": 0.0}}, "latency_ms": {"served": {"n": 40, "p50": 1083, "p95": 2554, "max": 3435}},
           "cache": {"hit_rate": {"value": 0.75}}}


def test_row_copies_the_stored_figures():
    assert rt.row(VERDICT, SUMMARY) == ["x9-real-004", "X9", "40", "PASS", "T2 40", "1", "1 to 0", "1083 / 2554", "0.75"]


def test_row_without_a_summary_shows_dashes():
    assert rt.row({**VERDICT, "passed": False}, None)[3:] == ["FAIL", "-", "-", "-", "-", "-"]


def test_build_separates_modes_lists_failures_and_unjudged_runs(tmp_path):
    put(tmp_path, "x9-real-004", verdict=VERDICT, summary=SUMMARY)
    bad = {**VERDICT, "run_id": "x1-mock-002", "mode": "mock", "scenario": "X1", "passed": False,
           "checks": [{"name": "tier", "ok": False, "detail": "got T3"}]}
    put(tmp_path, "x1-mock-002", verdict=bad)
    put(tmp_path, "l1-mock-001", run={"mode": "mock", "aborted": "RAM 793 MB below the 512 MB floor"})
    text = rt.build(tmp_path)
    mock_part, real_part = text.split("## real runs")
    assert "x1-mock-002" in mock_part and "x9-real-004" not in mock_part
    assert "x9-real-004" in real_part.split("## Failed checks")[0] and "x1-mock-002" not in real_part.split("## Failed checks")[0]
    assert "- `x1-mock-002` (mock): tier: got T3" in text
    assert "- `l1-mock-001` (mock): RAM 793 MB below the 512 MB floor" in text
    assert "l1-mock-001" not in mock_part  # an aborted run is never a table row


def test_empty_results_folder(tmp_path):
    assert rt.build(tmp_path).count("None.") == 4
