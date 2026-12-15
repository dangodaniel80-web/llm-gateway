"""monitoring/desktop_notifier.py: Alertmanager webhook in, Windows pop-up out (spec 10.3)."""
import json
import threading
import urllib.error
import urllib.request

import desktop_notifier as dn


def payload(status="firing", timescale="demo", summaries=("[DEMO] Most requests are slower than 5 s.",), alertname="LatencyFastBurn"):
    alerts = [{"status": status, "labels": {"alertname": alertname, "severity": "critical", "timescale": timescale},
               "annotations": {"summary": s, "runbook_url": "https://example.invalid/runbook#x"},
               "startsAt": "2026-12-14T10:00:00Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": f"f{i}"}
              for i, s in enumerate(summaries)]
    return {"version": "4", "status": status, "receiver": "phone-and-desktop", "groupLabels": {"alertname": alertname, "timescale": timescale},
            "commonLabels": {"alertname": alertname, "timescale": timescale}, "commonAnnotations": {}, "alerts": alerts}


def test_firing_and_resolved_titles():
    assert dn.toast_text(payload()) == ("FIRING: LatencyFastBurn [DEMO]", "[DEMO] Most requests are slower than 5 s.")
    title, _ = dn.toast_text(payload(status="resolved", timescale="real", summaries=("Most requests are slower than 5 s.",)))
    assert title == "RESOLVED: LatencyFastBurn"


def test_a_grouped_payload_gives_one_title_and_each_summary_once():
    p = payload(alertname="CloudTiersDown", summaries=("[DEMO] path breaker open", "[DEMO] account breaker open", "[DEMO] path breaker open"))
    assert dn.toast_text(p) == ("FIRING: CloudTiersDown [DEMO]", "[DEMO] path breaker open | [DEMO] account breaker open")


def test_body_is_cut_at_200_characters():
    assert len(dn.toast_text(payload(summaries=("x" * 500,)))[1]) == 200


def test_alert_text_never_reaches_the_command_line():  # review focus 5
    nasty = '"; Remove-Item C:\\x; $env:PATH `whoami` & <b>≤—\''
    calls = []

    class Done:
        returncode = 0

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return Done()

    assert dn.show_toast("FIRING: X", nasty, run=fake_run) is True
    args, kwargs = calls[0]
    assert not any(nasty in a or "Remove-Item" in a for a in args)
    assert kwargs["env"]["GW_TOAST_BODY"] == nasty and kwargs["env"]["GW_TOAST_TITLE"] == "FIRING: X"
    assert args[-1] == dn.TOAST_PS


def test_a_failed_toast_reports_false():
    class Failed:
        returncode = 1

    assert dn.show_toast("t", "b", run=lambda *a, **k: Failed()) is False

    def boom(*a, **k):
        raise OSError("no powershell")

    assert dn.show_toast("t", "b", run=boom) is False


def serve(tmp_path, shown):
    server = dn.make_server(0, tmp_path / "notifier.log", show=lambda t, b: shown.append((t, b)) or True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def post(url, body: bytes):
    req = urllib.request.Request(url + "/alertmanager", body, {"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_server_shows_and_logs_one_line_per_post(tmp_path):
    shown = []
    server, url = serve(tmp_path, shown)
    try:
        assert server.server_address[0] == "127.0.0.1"
        assert post(url, json.dumps(payload()).encode()) == 200
        assert post(url, json.dumps(payload(status="resolved")).encode()) == 200
    finally:
        server.shutdown()
    lines = [json.loads(l) for l in (tmp_path / "notifier.log").read_text(encoding="utf-8").splitlines()]
    assert [(l["status"], l["alertname"], l["timescale"], l["shown"]) for l in lines] == [
        ("firing", "LatencyFastBurn", "demo", True), ("resolved", "LatencyFastBurn", "demo", True)]
    assert all(l["received_utc"] <= l["shown_utc"] for l in lines)
    assert [t for t, _ in shown] == ["FIRING: LatencyFastBurn [DEMO]", "RESOLVED: LatencyFastBurn [DEMO]"]


def test_bad_json_is_refused_and_not_logged(tmp_path):
    shown = []
    server, url = serve(tmp_path, shown)
    try:
        assert post(url, b"{not json") == 400
        assert post(url, b"[1, 2]") == 400
        with urllib.request.urlopen(url + "/health", timeout=5) as r:
            assert r.status == 200
    finally:
        server.shutdown()
    assert not (tmp_path / "notifier.log").exists() and shown == []
