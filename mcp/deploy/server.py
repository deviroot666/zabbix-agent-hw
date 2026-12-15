"""deploy MCP server (stdio). The only write tools in the project, and only for the test app.

Run: python mcp/deploy/server.py   (the agent runner starts it for the deploy agent only)
"""
from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from deploy_tools import DeployError, DeployTools

server = MCPServer("deploy")
tools = DeployTools(run_id=os.environ.get("DEPLOY_RUN_ID", ""))  # set by the runner, not the agent


def _run(fn, *args) -> str:
    try:
        return fn(*args)
    except DeployError as e:
        raise ToolError(str(e)) from None


@server.tool()
def current_version() -> str:
    """Return the running test app version ("v1"/"v2" or null if absent), container status,
    and the last deploy/rollback record."""
    return _run(tools.current_version)


@server.tool()
def promote_candidate() -> str:
    """Fix stage only. Replace the running test app with this run's accepted fix image (the candidate).
    No input. Refused unless the board shows, after the latest patch, tests PASS, review 승인 and
    candidate observation PASS. Returns the deploy record with action "promote"."""
    return _run(tools.promote_candidate)


@server.tool()
def deploy(version: str) -> str:
    """Deploy the test app at the given version. Only "v1", "v2", "v3" or "v4" are accepted.
    Returns the deploy record {ts, action, from, to, result, health_status}. result "started"
    means the container is running; it does NOT mean the release is healthy (Zabbix decides)."""
    return _run(tools.deploy, version)


@server.tool()
def rollback() -> str:
    """Roll the test app back to the previous successfully started version from the deploy history.
    Returns the deploy record with action "rollback"."""
    return _run(tools.rollback)


if __name__ == "__main__":
    server.run()
