"""board MCP server (stdio). The role and the run's board file come from the environment,
set by the agent runner (BOARD_ROLE, BOARD_RUN_ID); the agent cannot choose either.

Run: python mcp/board/server.py
"""
from __future__ import annotations

import json
import os

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from board_store import Board, BoardError, board_path

server = MCPServer("board")
board = Board(board_path(os.environ.get("BOARD_RUN_ID", "")), os.environ.get("BOARD_ROLE", ""))


def _run(fn, *args, **kwargs) -> str:
    try:
        return json.dumps(fn(*args, **kwargs), ensure_ascii=False)
    except BoardError as e:
        raise ToolError(str(e)) from None


@server.tool()
def post_event(kind: str, content: str, evidence: list[str] | None = None, result: str | None = None) -> str:
    """Post a record to the shared board. Your role is the author (set by the system).

    kind: your role's kinds only - deploy agent "배포" (or "교체" for a fix swap), zabbix agent "관찰"
    (or "후보 관찰" for a fix candidate), dev agent "진단", review agent "검토".
    ("수정안" is recorded by the fix tools themselves and cannot be posted here.)
    content: what happened / what you concluded, in Korean, with times (+09:00).
    evidence: up to 10 short items - exact log lines or metric values with their timestamps.
    result: 배포 -> "started" | "completed" | "rolled_back" | "failed"; 관찰 / 후보 관찰 -> "PASS" | "FAIL";
    검토 -> "승인" | "반려"; 교체 -> "completed" | "failed"; 진단 -> omit.
    "completed" (배포) is refused unless an observation PASS was posted after the latest "started";
    "completed" (교체) is refused unless tests PASS, review 승인 and candidate PASS follow the latest patch.
    """
    return _run(board.post_event, kind, content, evidence, result)


@server.tool()
def get_events(since_id: int = 0, kind: str | None = None, author: str | None = None, limit: int = 50) -> str:
    """Read board records in time order. Filters: since_id (records with a larger id), kind
    (배포/관찰/진단/결정/평가, fix stage: 수정안/테스트/검토/후보 관찰/교체), author
    (deploy/zabbix/dev/review/orchestrator/chief). limit default 50, max 200."""
    return _run(board.get_events, since_id, kind, author, limit)


@server.tool()
def write_verdict(verdict: str, criteria: dict, summary: str) -> str:
    """Chief only, once per run. Record the collaboration evaluation.

    criteria: {"accuracy": {"verdict": "PASS|WARN|FAIL", "reason": "..."}, "consistency": {...},
               "evidence": {...}, "completeness": {...}, "speed": {...}}  - all five keys required.
    verdict: the overall result; must equal the worst criterion (any FAIL -> FAIL, else any WARN -> WARN).
    summary: a short Korean summary of the run.
    """
    return _run(board.write_verdict, verdict, criteria, summary)


if __name__ == "__main__":
    server.run()
