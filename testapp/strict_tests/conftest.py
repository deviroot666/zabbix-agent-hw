"""Shared fixture for the sandboxed tests: load the candidate app.py from SRC_DIR (default /src)."""
import importlib.util
import logging
import os
from pathlib import Path

import pytest

SRC = Path(os.environ.get("SRC_DIR", "/src")) / "app.py"


def load_app_module():
    spec = importlib.util.spec_from_file_location("candidate_app", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def make_app(tmp_path):
    mod = load_app_module()

    def make(env):
        log_path = tmp_path / "app.log"
        log = mod.make_logger(str(log_path))
        app = mod.App(os.environ.get("APP_VERSION", "v3"), env, log)
        for h in logging.getLogger("testapp").handlers:
            h.flush()
        return app, log_path
    return make


def log_text(path):
    for h in logging.getLogger("testapp").handlers:
        h.flush()
    return path.read_text(encoding="utf-8") if path.exists() else ""
