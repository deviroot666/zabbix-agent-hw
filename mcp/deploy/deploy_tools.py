"""Logic of the deploy MCP tools, kept apart from the MCP layer so tests can use a fake runner.

Target is fixed: the test app only (testapp/deploy.py). Versions v1..v4 only through deploy().
The v2 fault is not an input here: the orchestrator alone writes var/testapp_fault.
promote_candidate() swaps in an accepted fix image; it takes no input: the image tag comes from
the file the orchestrator wrote for this run (var/fix/<run_id>/candidate.json), and the board
must show tests PASS, review 승인 and candidate PASS after the latest patch.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "testapp"))
sys.path.append(str(REPO_ROOT / "mcp" / "board"))
from board_store import Board, BoardError, board_path  # noqa: E402
from deploy import ALLOWED, Deployer, DeployError  # noqa: E402

__all__ = ["ALLOWED", "DeployError", "DeployTools"]
FIX_DIR = REPO_ROOT / "var" / "fix"


class DeployTools:
    def __init__(self, deployer: Deployer | None = None, run_id: str = "", fix_dir: Path | None = None) -> None:
        self.d = deployer or Deployer()
        self.run_id, self.fix_dir = run_id, fix_dir

    def current_version(self) -> str:
        cur = self.d.current_version()
        last = next((r for r in reversed(self.d.history_records())
                     if r.get("action") in ("deploy", "rollback", "promote")), None)
        return json.dumps({**cur, "last_action": last}, ensure_ascii=False)

    def deploy(self, version: str) -> str:
        rec = self.d.deploy(version)  # raises DeployError for anything but v1..v4
        return json.dumps(rec, ensure_ascii=False)

    def rollback(self) -> str:
        return json.dumps(self.d.rollback(), ensure_ascii=False)

    def promote_candidate(self) -> str:
        if not self.run_id:
            raise DeployError("no scenario run")
        f = (self.fix_dir or FIX_DIR) / self.run_id / "candidate.json"
        if not f.exists():
            raise DeployError("no fix candidate in this run")
        tag = json.loads(f.read_text(encoding="utf-8")).get("tag", "")
        try:
            Board(board_path(self.run_id), "deploy")._require_candidate_ok()
        except BoardError as e:
            raise DeployError(str(e)) from None
        return json.dumps(self.d.promote(tag), ensure_ascii=False)
