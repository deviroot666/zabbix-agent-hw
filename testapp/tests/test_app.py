import pytest

import app as testapp


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def make(tmp_path):
    def _make(version, fault=None):
        log_path = tmp_path / "app.log"
        log = testapp.make_logger(str(log_path))
        clock = Clock()
        env = {"ORDERS_BACKEND": "memory"}
        if fault:
            env["FAULT_MODE"] = fault
        a = testapp.App(version, env, log, clock=clock)
        return a, clock, log_path
    return _make


def read(p):
    for h in testapp.logging.getLogger("testapp").handlers:
        h.flush()
    return p.read_text(encoding="utf-8")


def test_v1_healthy_and_batch_ok(make):
    a, clock, log = make("v1")
    clock.t += 3600
    assert a.health()[0] == 200
    assert a.orders()[0] == 200
    a.run_batch_once()
    text = read(log)
    assert "INFO testapp.batch batch ok processed=3 units=4" in text
    assert "ERROR" not in text


def test_v2_batch_fault_health_stays_ok(make):
    a, clock, log = make("v2", "batch")
    clock.t += 3600
    assert a.health() == (200, {"status": "ok", "version": "v2"})
    a.run_batch_once()
    text = read(log)
    assert "ERROR testapp.batch batch failed" in text and "KeyError: 'qty'" in text
    assert text.count("\n") == 1  # traceback folded into one line


def test_v2_config_fault_503_after_warmup_batch_ok(make):
    a, clock, log = make("v2", "config")
    assert a.health()[0] == 200  # warm-up: looks fine right after deploy
    clock.t += testapp.CONFIG_RELOAD_AFTER_S + 1
    code, body = a.health()
    assert code == 503 and body["status"] == "error"
    assert a.orders()[0] == 503
    a.run_batch_once()
    text = read(log)
    assert "ERROR testapp.config config missing ORDERS_BACKEND_URL" in text
    assert "batch ok" in text and "batch failed" not in text


def test_v1_ignores_fault_mode(make):
    a, clock, log = make("v1", "batch")
    clock.t += 3600
    a.run_batch_once()
    assert a.health()[0] == 200 and "ERROR" not in read(log)


def test_fault_not_in_log(make):
    a, clock, log = make("v2", "batch")
    a.log_main.info("STARTUP version=%s pid=%d", a.version, 1)
    assert "batch" not in read(log).split("STARTUP", 1)[1]


def test_log_line_format(make):
    a, clock, log = make("v1")
    a.log_main.info("STARTUP version=v1 pid=1")
    line = read(log).strip()
    ts, level, comp, rest = line.split(" ", 3)
    assert ts.endswith("+09:00") and level == "INFO" and comp == "testapp.main"
    assert rest == "STARTUP version=v1 pid=1"


def test_unknown_version_or_fault_rejected(tmp_path):
    log = testapp.make_logger(str(tmp_path / "x.log"))
    with pytest.raises(SystemExit):
        testapp.App("v3", {}, log)
    with pytest.raises(SystemExit):
        testapp.App("v2", {"FAULT_MODE": "oom"}, log)


def test_v2_without_fault_is_healthy(make):
    a, clock, log = make("v2", "none")
    clock.t += 3600
    a.run_batch_once()
    assert a.health() == (200, {"status": "ok", "version": "v2"})
    assert a.orders()[0] == 200 and "ERROR" not in read(log)
