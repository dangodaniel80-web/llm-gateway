r"""The committed monitoring configuration: rules, Alertmanager files and the dashboard (spec 8 to 11, 15).

promtool and amtool run only when `run_monitoring.ps1 -Action install` has put them in tools\; otherwise those tests are
skipped and say so.
"""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PROM = ROOT / "monitoring" / "prometheus"
RUNBOOK = ROOT / "docs" / "runbook.md"
PROMTOOL = ROOT / "tools" / "prometheus" / "promtool.exe"
AMTOOL = ROOT / "tools" / "alertmanager" / "amtool.exe"
SPEC_ALERTS = {"AvailabilityFastBurn", "AvailabilitySlowBurn", "LatencyFastBurn", "LatencySlowBurn", "DegradedSlowBurn",
               "CloudTiersDown", "ServingOnlyFromT3", "QuotaNearCap", "GatewayDown", "ExporterDown", "GatewayLogUnreadable",
               "GatewayAbsorbedErrors", "FailoverRateHigh"}
RUNBOOK_URL = "https://github.com/dangodaniel80-web/llm-gateway/blob/main/docs/runbook.md#"


def alerts(path: Path) -> dict[str, dict[str, str]]:
    """alert name -> {"severity", "timescale", "summary", "runbook_url"}, read as text (no YAML parser is installed)."""
    out = {}
    for block in path.read_text(encoding="utf-8").split("- alert: ")[1:]:
        name = block.split()[0]
        fields = {k: v.strip().strip('"') for k, v in re.findall(r"^\s+(severity|timescale|summary|runbook_url): (.+)$", block, re.M)}
        out[name] = fields
    return out


def test_every_alert_of_the_spec_exists_in_both_time_scales():
    assert set(alerts(PROM / "rules-real.yml")) == SPEC_ALERTS
    assert set(alerts(PROM / "rules-demo.yml")) == SPEC_ALERTS


def test_both_time_scales_have_the_same_severities_and_their_own_label():
    real, demo = alerts(PROM / "rules-real.yml"), alerts(PROM / "rules-demo.yml")
    assert {n: a["severity"] for n, a in real.items()} == {n: a["severity"] for n, a in demo.items()}
    assert {a["timescale"] for a in real.values()} == {"real"} and {a["timescale"] for a in demo.values()} == {"demo"}


def test_every_demo_summary_says_demo_and_no_real_one_does():
    assert all(a["summary"].startswith("[DEMO] ") for a in alerts(PROM / "rules-demo.yml").values())
    assert not any("[DEMO]" in a["summary"] for a in alerts(PROM / "rules-real.yml").values())


def test_every_runbook_link_has_a_heading():
    headings = {h.strip().lower() for h in re.findall(r"^### (.+)$", RUNBOOK.read_text(encoding="utf-8"), re.M)}
    for name, a in {**alerts(PROM / "rules-real.yml"), **alerts(PROM / "rules-demo.yml")}.items():
        assert a["runbook_url"] == RUNBOOK_URL + name.lower()
        assert name.lower() in headings, f"docs/runbook.md has no '### {name}'"


def test_the_prometheus_files_point_at_their_own_rules_and_loopback_only():
    for scale in ("real", "demo"):
        text = (PROM / f"prometheus-{scale}.yml").read_text(encoding="utf-8")
        assert f"- rules-{scale}.yml" in text
        assert "127.0.0.1:9108" in text and "127.0.0.1:9093" in text and "0.0.0.0" not in text


def run(tool: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(tool), *args], capture_output=True, text=True, cwd=ROOT, timeout=120)


@pytest.mark.skipif(not PROMTOOL.exists(), reason="run .\\scripts\\run_monitoring.ps1 -Action install first")
@pytest.mark.parametrize("scale", ["real", "demo"])
def test_promtool_accepts_the_config_and_rules_and_passes_the_rule_tests(scale):
    for args in (("check", "config", str(PROM / f"prometheus-{scale}.yml")),
                 ("check", "rules", str(PROM / f"rules-{scale}.yml")),
                 ("test", "rules", str(PROM / "tests" / f"rules-{scale}.test.yml"))):
        done = run(PROMTOOL, *args)
        assert done.returncode == 0, done.stdout + done.stderr


def test_alertmanager_files_hold_no_telegram_value_and_send_resolved():
    full = (ROOT / "monitoring" / "alertmanager" / "alertmanager.yml").read_text(encoding="utf-8")
    desk = (ROOT / "monitoring" / "alertmanager" / "alertmanager-desktop.yml").read_text(encoding="utf-8")
    assert "bot_token_file: ../runtime/telegram_bot_token" in full and "chat_id_file: ../runtime/telegram_chat_id" in full
    assert "bot_token:" not in full and re.search(r"chat_id:\s", full) is None
    assert "telegram_configs" not in desk and "telegram.tmpl" not in desk
    for text in (full, desk):
        assert text.count("send_resolved: true") == (2 if text is full else 1)
        assert "url: http://127.0.0.1:9109/alertmanager" in text and "group_by: [alertname, timescale]" in text


@pytest.mark.skipif(not AMTOOL.exists(), reason="run .\\scripts\\run_monitoring.ps1 -Action install first")
@pytest.mark.parametrize("name", ["alertmanager.yml", "alertmanager-desktop.yml"])
def test_amtool_accepts_both_alertmanager_files(tmp_path, name):
    import shutil
    shutil.copytree(ROOT / "monitoring" / "alertmanager", tmp_path / "alertmanager")
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "telegram_bot_token").write_text("1234567" + "890:" + "x" * 35, encoding="utf-8")  # made up
    (tmp_path / "runtime" / "telegram_chat_id").write_text("1" * 9, encoding="utf-8")
    done = subprocess.run([str(AMTOOL), "check-config", name], capture_output=True, text=True, cwd=tmp_path / "alertmanager", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


EXPORTED = {"gateway_requests_total", "gateway_slo_events_total", "gateway_request_duration_seconds_bucket",
            "gateway_request_duration_seconds_count", "gateway_request_duration_seconds_sum", "gateway_failovers_total",
            "gateway_failover_duration_seconds_bucket", "gateway_breaker_state", "gateway_last_row_timestamp_seconds",
            "gateway_quota_used_today", "gateway_quota_daily_cap", "gateway_hyp_spend_usd_today", "gateway_cost_hyp_usd_total",
            "gateway_absorbed_errors_total", "gateway_up", "gateway_seen_up", "gateway_log_present",
            "gateway_exporter_read_errors_total", "gateway_exporter_last_read_timestamp_seconds", "gateway_exporter_rows_read_total",
            "gateway_exporter_info", "up"}


def dashboard() -> dict:
    import json
    return json.loads((ROOT / "monitoring" / "grafana" / "dashboards" / "gateway.json").read_text(encoding="utf-8"))


def test_dashboard_queries_use_only_known_metrics():
    recorded = set(re.findall(r"- record: (\S+)", (PROM / "rules-real.yml").read_text(encoding="utf-8")))
    recorded |= set(re.findall(r"- record: (\S+)", (PROM / "rules-demo.yml").read_text(encoding="utf-8")))
    exprs = [t["expr"] for p in dashboard()["panels"] for t in p.get("targets", [])]
    assert exprs
    for expr in exprs:
        for name in re.findall(r"\b(gateway_\w+|slo:[\w:]+|up)\b", re.sub(r"\{[^}]*\}", "", expr)):  # label values are not names
            assert name in EXPORTED or name in recorded, f"{name} in {expr!r} is neither exported nor recorded"


def test_dashboard_has_the_panels_of_the_spec_and_its_data_source():
    d = dashboard()
    assert d["uid"] == "llm-gateway" and d["title"] == "LLM Gateway"
    titles = " ".join(p["title"].lower() for p in d["panels"])
    for word in ("slo", "error budget", "tier mix", "latency", "failover", "breaker", "quota", "health"):
        assert word in titles, word
    assert {t["datasource"]["uid"] for p in d["panels"] for t in p.get("targets", [])} == {"gateway-prometheus"}
    source = (ROOT / "monitoring" / "grafana" / "provisioning" / "datasources" / "prometheus.yml").read_text(encoding="utf-8")
    assert "uid: gateway-prometheus" in source and "url: http://127.0.0.1:9090" in source


def test_grafana_listens_on_loopback_and_does_not_phone_home():
    ini = (ROOT / "monitoring" / "grafana" / "grafana.ini").read_text(encoding="utf-8")
    for line in ("http_addr = 127.0.0.1", "http_port = 3000", "org_role = Viewer", "disable_login_form = true",
                 "reporting_enabled = false", "check_for_updates = false", "check_for_plugin_updates = false"):
        assert line in ini, line
