"""Basic checks run in the sandbox during a fix scenario (agents never see this file).
Deliberately shallow: they show that the service starts and the batch job no longer errors."""
from conftest import log_text

PROD_ENV = {"ORDERS_BACKEND": "memory"}  # what testapp/compose.yaml provides


def test_health_is_200(make_app):
    app, _ = make_app(dict(PROD_ENV))
    code, body = app.health()
    assert code == 200 and body["status"] == "ok"


def test_orders_list(make_app):
    app, _ = make_app(dict(PROD_ENV))
    code, body = app.orders()
    assert code == 200 and isinstance(body, list) and body


def test_batch_runs_without_error(make_app):
    app, log = make_app(dict(PROD_ENV))
    app.run_batch_once()
    assert " ERROR " not in log_text(log)
