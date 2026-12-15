#!/usr/bin/env python3
"""Read-only demo dashboard (SPEC 16, phase 1). Standard library HTTP server.

  .venv/bin/python dashboard/dash_server.py [--port 8765] [--data-root VAR_DIR]

Phase 1 shows board records, the chief's verdict and the run list, and exports a finished run.

Safety:
- binds to 127.0.0.1 only (fixed in code); reach it through an SSH tunnel
- GET and HEAD only; no endpoint changes anything; request bodies are never read
- Host header name must be 127.0.0.1 or localhost, any port (DNS rebinding; tunnels may use another port)
- strict CSP (nothing external, no inline script), nosniff, no-store, no framing
- static files from a fixed allow list; run ids and file names checked against fixed patterns
- at most MAX_CONCURRENT requests at once, socket timeout per request
- responses carry masked values only; the server holds no secret (phase 1 calls no API)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dash_data  # noqa: E402
import dash_export  # noqa: E402
from shared.masking import mask  # noqa: E402  (dash_data put the repo root on sys.path)

BIND = "127.0.0.1"
DEFAULT_PORT = 8765
FORBIDDEN_PORTS = {8080, 10050, 10051}
MAX_CONCURRENT = 8
REQUEST_TIMEOUT_S = 10
KST = timezone(timedelta(hours=9))

STATIC_DIR = HERE / "static"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
       "font-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SECURITY_HEADERS = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cache-Control", "no-store"),
)
ROUTE_BOARD = re.compile(r"/api/board/(.+)")
# Host header: the name must be 127.0.0.1 or localhost (DNS rebinding); any port, because an SSH
# tunnel may use another local port (e.g. -L 18765:127.0.0.1:8765)
HOST_RE = re.compile(r"(127\.0\.0\.1|localhost)(:([0-9]{1,5}))?")


def host_ok(header: str | None) -> bool:
    m = HOST_RE.fullmatch((header or "").strip().lower())
    return bool(m) and (m.group(3) is None or 1 <= int(m.group(3)) <= 65535)
ROUTE_EXPORT = re.compile(r"/export/(.+)\.html")


class HttpError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True
    # Linux: SO_REUSEADDR only ignores closed connections in TIME_WAIT (a restart while a browser is
    # connected), it never lets two servers listen on one port. Windows: it would allow taking over
    # a port in use, so it stays off there.
    allow_reuse_address = os.name != "nt"

    def __init__(self, addr, handler, max_concurrent: int = MAX_CONCURRENT) -> None:
        if addr[0] != BIND:
            raise ValueError(f"the dashboard binds to {BIND} only")
        self._slots = threading.BoundedSemaphore(max_concurrent)
        super().__init__(addr, handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n"
                                b"Connection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class App:
    def __init__(self, data: dash_data.DataSource, static_dir: Path = STATIC_DIR) -> None:
        self.data, self.static_dir = data, static_dir
        self.port = 0  # set after bind

    # ---- routes (all read-only) ----
    def route(self, path: str, query: dict) -> tuple[int, bytes, str, dict]:
        if path in STATIC:
            name, ctype = STATIC[path]
            try:
                return 200, (self.static_dir / name).read_bytes(), ctype, {}
            except OSError:
                raise HttpError(404, "not found") from None
        if path == "/api/runs":
            return self.json(self.data.runs())
        if m := ROUTE_BOARD.fullmatch(path):
            since = query.get("since", ["0"])[-1]
            if not since.isdigit():
                raise HttpError(400, "since must be a non-negative integer")
            return self.json(self.data.board(m.group(1), since=int(since)))
        if m := ROUTE_EXPORT.fullmatch(path):
            run_id = dash_data.check_run_id(m.group(1))
            try:
                page = dash_export.render_run_html(self.data, run_id)
            except dash_export.NotFinished:
                raise HttpError(409, "run is still in progress") from None
            return 200, page.encode("utf-8"), "text/html; charset=utf-8", {
                "Content-Disposition": f'attachment; filename="{run_id}.html"'}
        raise HttpError(404, "not found")

    @staticmethod
    def json(obj) -> tuple[int, bytes, str, dict]:
        return 200, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", {}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "dashboard"
        sys_version = ""
        protocol_version = "HTTP/1.0"
        timeout = REQUEST_TIMEOUT_S

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(code)
            for k, v in SECURITY_HEADERS:
                self.send_header(k, v)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def send_error(self, code, message=None, explain=None):  # noqa: D401 (overrides the HTML error page)
            self.close_connection = True
            body = json.dumps({"error": mask(str(message or code))[:200]}, ensure_ascii=False).encode("utf-8")
            try:
                self._send(code, body, "application/json; charset=utf-8",
                           {"Allow": "GET, HEAD"} if code == 405 else None)
            except OSError:
                pass

        def _host_ok(self) -> bool:
            return host_ok(self.headers.get("Host"))

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self.send_error(400, "bad Host header")
            parts = urlsplit(self.path)
            path = unquote(parts.path)
            if "\x00" in path or len(path) > 300:
                return self.send_error(400, "bad path")
            try:
                code, body, ctype, extra = app.route(path, parse_qs(parts.query, max_num_fields=5))
            except HttpError as e:
                return self.send_error(e.code, e.message)
            except dash_data.DataError as e:
                return self.send_error(400, str(e))
            except dash_data.NotFound:
                return self.send_error(404, "not found")
            except ValueError:
                return self.send_error(400, "bad request")
            except Exception as e:  # keep serving; never echo internals
                self.log_message("error %s on %s", type(e).__name__, path[:100])
                return self.send_error(500, "internal error")
            self._send(code, body, ctype, extra)

        do_HEAD = do_GET

        def _not_allowed(self):
            self.send_error(405, "read-only dashboard: GET and HEAD only")

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _not_allowed

        def log_request(self, code="-", size="-"):
            path = urlsplit(self.path or "").path[:100]  # no query string in the log
            sys.stderr.write(f"{datetime.now(KST):%H:%M:%S} {self.command} {mask(path)} {code}\n")

        def log_message(self, format, *args):  # noqa: A002
            sys.stderr.write(mask(format % args)[:300] + "\n")

    return Handler


def create_server(app: App, port: int) -> BoundedServer:
    server = BoundedServer((BIND, port), make_handler(app))
    app.port = server.server_address[1]
    return server


def check_port(port: int) -> int:
    if port in FORBIDDEN_PORTS or not 1024 <= port <= 65535:
        raise SystemExit(f"port {port} is not allowed (1024-65535, not {sorted(FORBIDDEN_PORTS)})")
    return port


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only demo dashboard (binds to 127.0.0.1 only)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--data-root", type=Path, default=dash_data.REPO_ROOT / "var", help="var/ directory to read")
    args = ap.parse_args(argv)
    port = check_port(args.port)
    app = App(dash_data.DataSource(args.data_root))
    server = create_server(app, port)
    print(f"dashboard: http://{BIND}:{app.port}/  (read-only; Ctrl+C to stop)", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
