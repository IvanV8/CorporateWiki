"""Приёмник алертов Alertmanager: пишет уведомления в файл и отдаёт их по HTTP.

POST /alerts  — webhook Alertmanager
GET  /alerts  — последние 100 уведомлений (JSON)
GET  /health  — healthcheck
"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA_DIR = Path(os.environ.get("ALERTS_DIR", "/data"))
LOG = DATA_DIR / "alerts.log"
RECENT: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        pass

    def _send(self, status: int, payload: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, b'{"status":"ok"}')
            return
        if self.path == "/alerts":
            self._send(200, json.dumps(RECENT[-100:], ensure_ascii=False).encode())
            return
        self._send(404, b'{"error":"not found"}')

    def do_POST(self) -> None:
        if self.path != "/alerts":
            self._send(404, b'{"error":"not found"}')
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            self._send(400, b'{"error":"invalid json"}')
            return
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        RECENT.append(payload)
        del RECENT[:-200]
        self._send(200, b'{"status":"accepted"}')


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("PORT", "8099"))
    print(f"alerts sink on :{port}, log={LOG}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
