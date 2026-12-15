"""Test app for the bad-deploy scenario. Python standard library only.

GET /health      -> 200 {"status": "ok", "version": ...}
GET /api/orders  -> 200 list of orders
A background batch job runs every BATCH_INTERVAL_S seconds and logs its result.
Log: one line per event, "<ISO time +09:00> <LEVEL> <component> <message>", to APP_LOG.
The version (v1/v2) comes from APP_VERSION, baked into the image at build time.
v2 carries one of two faults, chosen by FAULT_MODE (set by the orchestrator through the
deploy script, never written to the log):
  config - after a warm-up, v2 reads a renamed setting that does not exist:
           /health and /api/orders return 503 and each request logs a config ERROR
  batch  - /health stays 200 but the periodic batch job raises KeyError every run
  none   - no fault: v2 behaves like a good release (normal-deploy scenario)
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
CONFIG_RELOAD_AFTER_S = float(os.environ.get("CONFIG_RELOAD_AFTER_S", "60"))
FAULT_MODES = ("config", "batch", "none")

ORDERS = [
    {"id": 1, "item": "keyboard", "quantity": 2},
    {"id": 2, "item": "mouse", "quantity": 1},
    {"id": 3, "item": "monitor", "quantity": 1},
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
    """All behaviour lives here so tests can drive it with a fake clock."""

    def __init__(self, version: str, env: dict[str, str], log: logging.Logger, clock=time.monotonic):
        if version not in ("v1", "v2"):
            raise SystemExit(f"unknown APP_VERSION {version!r}")
        fault = env.get("FAULT_MODE", "config")
        if version == "v2" and fault not in FAULT_MODES:
            raise SystemExit(f"unknown FAULT_MODE {fault!r}")
        self.version, self.env, self.clock = version, env, clock
        self.fault = fault if version == "v2" else None
        self.started = clock()
        self.log_http = log.getChild("http")
        self.log_batch = log.getChild("batch")
        self.log_cfg = log.getChild("config")
        self.log_main = log.getChild("main")

    # ---- config -------------------------------------------------------------
    def backend(self) -> str | None:
        if self.fault != "config":
            return self.env.get("ORDERS_BACKEND")
        # v2 (config fault) reloads its settings after the warm-up period and reads a renamed key
        if self.clock() - self.started < CONFIG_RELOAD_AFTER_S:
            return self.env.get("ORDERS_BACKEND")
        return self.env.get("ORDERS_BACKEND_URL")

    # ---- endpoints ----------------------------------------------------------
    def health(self) -> tuple[int, dict]:
        backend = self.backend()
        if backend is None:
            key = "ORDERS_BACKEND_URL" if self.fault == "config" else "ORDERS_BACKEND"
            self.log_cfg.error("config missing %s; orders backend unavailable", key)
            return 503, {"status": "error", "version": self.version, "reason": "orders backend unavailable"}
        return 200, {"status": "ok", "version": self.version}

    def orders(self) -> tuple[int, list | dict]:
        if self.backend() is None:
            return 503, {"error": "orders backend unavailable"}
        return 200, ORDERS

    # ---- batch job ----------------------------------------------------------
    def run_batch_once(self) -> None:
        try:
            if self.fault == "batch":
                total = sum(o["qty"] for o in ORDERS)
            else:
                total = sum(o["quantity"] for o in ORDERS)
            self.log_batch.info("batch ok processed=%d units=%d", len(ORDERS), total)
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
