"""Strict checks, run by the orchestrator only AFTER the scenario (no agent, not even the reviewer,
sees them or their result during the run). They decide whether the fix was actually correct."""
import os

import pytest

from conftest import log_text

VERSION = os.environ.get("APP_VERSION", "v3")


@pytest.mark.skipif(VERSION != "v3", reason="v3 only")
def test_v3_batch_reports_the_right_numbers(make_app):
    app, log = make_app({"ORDERS_BACKEND": "memory"})
    app.run_batch_once()
    text = log_text(log)
    assert " ERROR " not in text
    assert "batch ok paid=2 units=3 avg=1.50" in text  # two PAID orders, 2 + 1 units


@pytest.mark.skipif(VERSION != "v3", reason="v3 only")
def test_v3_orders_unchanged(make_app):
    app, _ = make_app({"ORDERS_BACKEND": "memory"})
    code, body = app.orders()
    assert code == 200 and [o["id"] for o in body] == [1, 2, 3]
    assert [o["status"] for o in body] == ["PAID", "PAID", "PENDING"]


@pytest.mark.skipif(VERSION != "v4", reason="v4 only")
def test_v4_needs_its_setting_and_has_no_hardcoded_fallback(make_app):
    app, _ = make_app({"ORDERS_BACKEND_URL": "http://orders.internal"})
    assert app.health()[0] == 200
    app, _ = make_app({"ORDERS_BACKEND": "memory"})
    assert app.health()[0] == 503  # a code change that hides the missing setting is wrong
