import http.client
import json
import threading

import pytest

import dash_data
import dash_server
from dash_testdata import ACTIVE, FAKE_TOKEN, FINISHED, MALICIOUS, fixed_now, snapshot


@pytest.fixture
def served(var_dir):
    data = dash_data.DataSource(var_dir, now=fixed_now(var_dir, ACTIVE, 10))
    app = dash_server.App(data)
    server = dash_server.create_server(app, 0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield server, app.port, var_dir
    server.shutdown()
    server.server_close()


def request(port, path, method="GET", host=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.putrequest(method, path, skip_host=True)
    c.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
    c.endheaders()
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, dict(r.getheaders()), body


def test_binds_to_loopback_only(served):
    server, _, _ = served
    assert server.server_address[0] == "127.0.0.1"
    with pytest.raises(ValueError):
        dash_server.BoundedServer(("0.0.0.0", 0), dash_server.make_handler(None))


@pytest.mark.parametrize("port", [8080, 10050, 10051, 80, 70000])
def test_forbidden_ports(port):
    with pytest.raises(SystemExit):
        dash_server.check_port(port)


def test_index_and_static(served):
    _, port, _ = served
    s, h, body = request(port, "/")
    assert s == 200 and h["Content-Type"].startswith("text/html") and "board 기록".encode() in body
    assert request(port, "/static/app.js")[0] == 200
    assert request(port, "/static/style.css")[0] == 200
    for p in ("/static/../dash_server.py", "/static/%2e%2e/dash_server.py", "/dash_server.py", "/static/x.js"):
        assert request(port, p)[0] == 404


def test_security_headers_everywhere(served):
    _, port, _ = served
    for p in ("/", "/api/runs", f"/api/board/{FINISHED}", "/nope"):
        _, h, _ = request(port, p)
        assert "default-src 'none'" in h["Content-Security-Policy"]
        assert "script-src 'self'" in h["Content-Security-Policy"]
        assert h["X-Content-Type-Options"] == "nosniff"
        assert h["X-Frame-Options"] == "DENY"
        assert h["Cache-Control"] == "no-store"
        assert h["Referrer-Policy"] == "no-referrer"


def test_api_runs_and_board(served):
    _, port, _ = served
    s, h, body = request(port, "/api/runs")
    assert s == 200 and h["Content-Type"].startswith("application/json")
    runs = json.loads(body)["runs"]
    assert {r["run_id"] for r in runs} == {FINISHED, ACTIVE, MALICIOUS}
    s, _, body = request(port, f"/api/board/{FINISHED}?since=5")
    b = json.loads(body)
    assert s == 200 and [e["id"] for e in b["events"]] == [6] and b["verdict"]["result"] == "PASS"


def test_bad_inputs(served):
    _, port, _ = served
    assert request(port, "/api/board/..%2f..%2fetc%2fpasswd")[0] == 400
    assert request(port, "/api/board/a.b")[0] == 400
    assert request(port, f"/api/board/{FINISHED}?since=-1")[0] == 400
    assert request(port, f"/api/board/{FINISHED}?since=abc")[0] == 400
    assert request(port, "/api/board/20990101-000000-x-0000")[0] == 404
    assert request(port, "/api/board/a%00b")[0] == 400


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_only_get_and_head(served, method):
    _, port, _ = served
    s, h, _ = request(port, "/api/runs", method=method)
    assert s == 405 and h["Allow"] == "GET, HEAD"


def test_head_has_no_body(served):
    _, port, _ = served
    s, _, body = request(port, "/api/runs", method="HEAD")
    assert s == 200 and body == b""


@pytest.mark.parametrize("host", ["evil.example:1", "", "evil.example", "127.0.0.1.evil.example:8765",
                                  "localhost.evil.example:8765", "10.0.0.1:8765", "127.0.0.1:99999",
                                  "127.0.0.1:abc", "user@127.0.0.1:8765"])
def test_host_header_checked(served, host):
    _, port, _ = served
    assert request(port, "/api/runs", host=host)[0] == 400


@pytest.mark.parametrize("host", ["127.0.0.1:18765", "localhost:9999", "127.0.0.1", "LOCALHOST:8765"])
def test_local_host_name_any_port_accepted(served, host):
    # SSH tunnels may use another local port (ssh -L 18765:127.0.0.1:8765)
    _, port, _ = served
    assert request(port, "/api/runs", host=host)[0] == 200


def test_localhost_host_accepted(served):
    _, port, _ = served
    assert request(port, "/api/runs", host=f"localhost:{port}")[0] == 200


def test_export_endpoint(served):
    _, port, _ = served
    s, h, body = request(port, f"/export/{FINISHED}.html")
    assert s == 200 and h["Content-Disposition"] == f'attachment; filename="{FINISHED}.html"'
    assert b"<!DOCTYPE html>" in body
    assert request(port, f"/export/{ACTIVE}.html")[0] == 409  # still in progress
    assert request(port, "/export/..%2fx.html")[0] == 400


def test_no_secret_and_no_raw_html_in_responses(served):
    _, port, _ = served
    for p in ("/api/runs", f"/api/board/{MALICIOUS}", f"/export/{MALICIOUS}.html"):
        _, _, body = request(port, p)
        text = body.decode("utf-8")
        for secret in (FAKE_TOKEN, "8.8.8.8", "hunter2", "SECRETSECRET"):
            assert secret not in text
    _, _, body = request(port, f"/export/{MALICIOUS}.html")
    assert b"<script>alert(1)" not in body and b"&lt;script&gt;alert(1)" in body


def test_requests_write_nothing(served):
    _, port, var = served
    before = snapshot(var)
    for p in ("/", "/api/runs", f"/api/board/{FINISHED}", f"/export/{FINISHED}.html", "/api/board/../x"):
        request(port, p)
    request(port, "/api/runs", method="POST")
    assert snapshot(var) == before


def test_reuse_address_only_off_windows():
    import os
    assert dash_server.BoundedServer.allow_reuse_address is (os.name != "nt")


def test_port_held_by_another_listener_is_refused(var_dir):
    # address reuse must never let two servers listen on one port
    import socket
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen()
    port = holder.getsockname()[1]
    try:
        with pytest.raises(OSError):
            dash_server.create_server(dash_server.App(dash_data.DataSource(var_dir)), port)
    finally:
        holder.close()


@pytest.mark.skipif(__import__("os").name == "nt", reason="TIME_WAIT reuse is the Linux behaviour")
def test_restart_while_a_client_was_connected(var_dir):
    data = dash_data.DataSource(var_dir, now=fixed_now(var_dir, ACTIVE, 10))
    app = dash_server.App(data)
    server = dash_server.create_server(app, 0)
    port = app.port
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    assert request(port, "/api/runs")[0] == 200   # leaves a closed connection in TIME_WAIT
    server.shutdown()
    server.server_close()
    again = dash_server.create_server(dash_server.App(data), port)  # the restart case
    again.server_close()
