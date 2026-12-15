"""fix MCP server (stdio), for the automatic fix stage (SPEC 17).

Started by the agent runner with FIX_ROLE (dev | review) and FIX_RUN_ID; the agent chooses neither.
Each tool checks the role again, so a review agent cannot submit and a dev agent cannot read the
official test result. There is no shell, no docker and no file path in any tool input.

Run: python mcp/fix/server.py   (only for the fixer and review agents)
"""
from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from fix_tools import TOOLS_OF_ROLE, FixError, FixWorkspace

ROLE = os.environ.get("FIX_ROLE", "")
server = MCPServer("fix")
_ws: FixWorkspace | None = None


def _run(tool: str, fn_name: str, *args) -> str:
    global _ws
    if tool not in TOOLS_OF_ROLE.get(ROLE, ()):
        raise ToolError(f"tool '{tool}' is not available to the {ROLE or 'unknown'} role")
    try:
        if _ws is None:
            _ws = FixWorkspace(os.environ.get("FIX_RUN_ID", ""))
        return getattr(_ws, fn_name)(*args)
    except FixError as e:
        raise ToolError(str(e)) from None


@server.tool()
def read_source(which: str = "original") -> str:
    """Read the test app's source file (app.py) of the version being fixed, with line numbers.
    which: "original" (as deployed) or "patched" (after an accepted patch)."""
    return _run("read_source", "read_source", which)


@server.tool()
def submit_patch(edits: list[dict], rationale: str) -> str:
    """Propose a fix to app.py as exact text replacements, applied to a copy (never the repository).
    edits: [{"old_text": "...", "new_text": "..."}] - each old_text must occur exactly once in the
    ORIGINAL file; at most 5 edits and 20 changed lines in total. A new submission replaces the last one.
    Refused: imports, '__' names, getattr/setattr/globals/locals/vars/eval/exec/open, and anything
    that runs commands, opens connections or changes files. rationale: why this fixes the cause (Korean).
    The result is recorded on the board as kind 수정안 (제출 or 규칙 위반). At most 3 submissions."""
    return _run("submit_patch", "submit_patch", edits, rationale)


@server.tool()
def run_tests() -> str:
    """Run the test suite against the accepted patch in an isolated container. Returns counts and the
    names of failing tests (not the test code). At most 2 runs."""
    return _run("run_tests", "run_tests")


@server.tool()
def decline_patch(reason: str) -> str:
    """Decide that the code should NOT be changed (e.g. the cause is configuration, not code).
    Recorded on the board as kind 수정안, result 수정 안 함."""
    return _run("decline_patch", "decline_patch", reason)


@server.tool()
def get_patch() -> str:
    """Review only. The decision (patch / decline / rejected), the patch's unified diff and the author's rationale."""
    return _run("get_patch", "get_patch")


@server.tool()
def get_test_result() -> str:
    """Review only. The orchestrator's official test run on the submitted patch: ok, counts, failing test names."""
    return _run("get_test_result", "get_test_result")


if __name__ == "__main__":
    server.run()
