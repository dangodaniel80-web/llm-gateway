r"""Desktop pop-ups for Alertmanager (Milestone 10, docs/monitoring-spec.md section 10.3). Standard library only.

    .\.venv\Scripts\python.exe monitoring\desktop_notifier.py --log monitoring\runtime\notifier.log

Alertmanager posts its webhook JSON to http://127.0.0.1:9109/alertmanager; each post becomes one Windows toast and one
JSON line in the log (received time, shown time, status, alert), which the demo measures from. The alert text reaches
PowerShell only through two environment variables, so text inside an alert can never run as a command.
"""
import argparse
import json
import os
import subprocess
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

BODY_MAX = 200
# Windows' own toast API, reached from Windows PowerShell; CreateTextNode keeps the alert text as text.
TOAST_PS = (
    "$m=[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
    "$x=$m::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
    "$t=$x.GetElementsByTagName('text');"
    "[void]$t.Item(0).AppendChild($x.CreateTextNode($env:GW_TOAST_TITLE));"
    "[void]$t.Item(1).AppendChild($x.CreateTextNode($env:GW_TOAST_BODY));"
    "$m::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def toast_text(payload: dict) -> tuple[str, str]:
    """(title, body) of one Alertmanager notification: one title per group, each summary once."""
    common = payload.get("commonLabels") or {}
    alerts = payload.get("alerts") or []
    name = (payload.get("groupLabels") or {}).get("alertname") or common.get("alertname") or "alert"
    title = f"{'FIRING' if payload.get('status') == 'firing' else 'RESOLVED'}: {name}"
    if common.get("timescale") == "demo":
        title += " [DEMO]"
    summaries = list(dict.fromkeys((a.get("annotations") or {}).get("summary", "") for a in alerts))
    return title, " | ".join(s for s in summaries if s)[:BODY_MAX]


def show_toast(title: str, body: str, run: Callable = subprocess.run) -> bool:
    """Show one toast; True when PowerShell reported success."""
    try:
        done = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", TOAST_PS],
                   env={**os.environ, "GW_TOAST_TITLE": title, "GW_TOAST_BODY": body}, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def make_server(port: int, log_path: Path, show: Callable[[str, str], bool] = show_toast) -> ThreadingHTTPServer:
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # the notifier log is the record; keep the console quiet
            pass

        def _reply(self, status: int) -> None:
            body = json.dumps({"ok": status == 200}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            self._reply(200 if self.path == "/health" else 404)

        def do_POST(self) -> None:
            received = utc_now()
            if self.path != "/alertmanager":
                return self._reply(404)
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            except (ValueError, UnicodeDecodeError):
                return self._reply(400)
            if not isinstance(payload, dict):
                return self._reply(400)
            title, body = toast_text(payload)
            shown = show(title, body)
            common = payload.get("commonLabels") or {}
            line = {"received_utc": received, "shown_utc": utc_now(), "status": payload.get("status"),
                    "alertname": (payload.get("groupLabels") or {}).get("alertname") or common.get("alertname"),
                    "timescale": common.get("timescale"), "shown": shown}
            with lock:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(line) + "\n")
            self._reply(200)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Show Alertmanager notifications as Windows pop-ups.")
    p.add_argument("--port", type=int, default=9109)
    p.add_argument("--log", type=Path, default=Path(__file__).resolve().parent / "runtime" / "notifier.log")
    a = p.parse_args(argv)
    server = make_server(a.port, a.log)
    print(f"desktop notifier on 127.0.0.1:{server.server_address[1]}, log {a.log}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
