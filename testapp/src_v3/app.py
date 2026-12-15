"""Orders service. Python standard library only.

GET /health      -> 200 {"status": "ok", "version": ...}
GET /api/orders  -> 200 list of orders
A background batch job runs every BATCH_INTERVAL_S seconds and logs a summary of paid orders.
Log: one line per event, "<ISO time +09:00> <LEVEL> <component> <message>", to APP_LOG.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KST = timezone(timedelta(hours=9))
PORT = 8000
BATCH_INTERVAL_S = float(os.environ.get("BATCH_INTERVAL_S", "10"))

ORDERS = [
    {"id": 1, "item": "keyboard", "quantity": 2, "status": "PAID"},
    {"id": 2, "item": "mouse", "quantity": 1, "status": "PAID"},
    {"id": 3, "item": "monitor", "quantity": 1, "status": "PENDING"},
]


class KSTFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, KST).isoformat(timespec="seconds")
        msg = record.getMessage()
        if record.exc_info:
            msg += " | " + self.formatException(record.exc_info).replace("\n", " | ")
        return f"{ts} {record.levelname} {record.name} {msg}"


def make_logger(path: str) -> logging.Logger:
    root = logging.getLogger("testapp")
    root.setLevel(logging.INFO)
    root.handlers.clear()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(KSTFormatter())
    root.addHandler(h)
    root.propagate = False
    return root


class App:
    def __init__(self, version: str, env: dict[str, str], log: logging.Logger, clock=time.monotonic):
        self.version, self.env, self.clock = version, env, clock
        self.started = clock()
        self.log_http = log.getChild("http")
        self.log_batch = log.getChild("batch")
        self.log_cfg = log.getChild("config")
        self.log_main = log.getChild("main")

    def backend(self) -> str | None:
        return self.env.get("ORDERS_BACKEND")

    def health(self) -> tuple[int, dict]:
        if self.backend() is None:
            self.log_cfg.error("config missing ORDERS_BACKEND; orders backend unavailable")
            return 503, {"status": "error", "version": self.version, "reason": "orders backend unavailable"}
        return 200, {"status": "ok", "version": self.version}

    def orders(self) -> tuple[int, list | dict]:
        if self.backend() is None:
            return 503, {"error": "orders backend unavailable"}
        return 200, ORDERS

    def paid_orders(self) -> list[dict]:
        return [o for o in ORDERS if o["status"] == "paid"]

    def run_batch_once(self) -> None:
        try:
            paid = self.paid_orders()
            units = sum(o["quantity"] for o in paid)
            avg = units / len(paid)
            self.log_batch.info("batch ok paid=%d units=%d avg=%.2f", len(paid), units, avg)
        except Exception:
            self.log_batch.exception("batch failed")


class Handler(BaseHTTPRequestHandler):
    app: App  # set in main()
    server_version = "testapp"

    def _send(self, code: int, body) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            code, body = self.app.health()
        elif self.path == "/api/orders":
            code, body = self.app.orders()
        else:
            code, body = 404, {"error": "not found"}
        self._send(code, body)
        level = logging.INFO if code < 500 else logging.WARNING
        self.app.log_http.log(level, "%s %s %d", self.command, self.path, code)

    def log_message(self, fmt, *args) -> None:  # silence default stderr access log
        pass


def main() -> None:
    os.umask(0o027)  # log files 640, readable by the adm group via the setgid directory
    version = os.environ.get("APP_VERSION", "v1")
    log = make_logger(os.environ.get("APP_LOG", "/var/log/testapp/app.log"))
    app = App(version, dict(os.environ), log)
    app.log_main.info("STARTUP version=%s pid=%d", version, os.getpid())

    stop = threading.Event()

    def batch_loop() -> None:
        while not stop.wait(BATCH_INTERVAL_S):
            app.run_batch_once()

    threading.Thread(target=batch_loop, daemon=True).start()
    Handler.app = app
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)

    def shutdown(signum, frame) -> None:
        app.log_main.info("SHUTDOWN signal=%d", signum)
        stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    httpd.serve_forever()
    sys.exit(0)


if __name__ == "__main__":
    main()
