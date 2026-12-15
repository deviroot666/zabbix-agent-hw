"""Logic of the deploy MCP tools, kept apart from the MCP layer so tests can use a fake runner.

Target is fixed: the test app only (testapp/deploy.py). Versions v1 and v2 only.
The v2 fault is not an input here: the orchestrator alone writes var/testapp_fault.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "testapp"))
from deploy import ALLOWED, Deployer, DeployError  # noqa: E402

__all__ = ["ALLOWED", "DeployError", "DeployTools"]


class DeployTools:
    def __init__(self, deployer: Deployer | None = None) -> None:
        self.d = deployer or Deployer()

    def current_version(self) -> str:
        cur = self.d.current_version()
        last = next((r for r in reversed(self.d.history_records()) if r.get("action") in ("deploy", "rollback")), None)
        return json.dumps({**cur, "last_action": last}, ensure_ascii=False)

    def deploy(self, version: str) -> str:
        rec = self.d.deploy(version)  # raises DeployError for anything but v1/v2
        return json.dumps(rec, ensure_ascii=False)

    def rollback(self) -> str:
        return json.dumps(self.d.rollback(), ensure_ascii=False)
