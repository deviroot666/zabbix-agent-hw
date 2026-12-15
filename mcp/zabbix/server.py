"""zabbix MCP server (stdio, read-only).

Environment: ZABBIX_URL, ZABBIX_API_TOKEN, optional ZABBIX_TIMEOUT_S, DISPLAY_TZ.
Run: python mcp/zabbix/server.py   (an MCP client starts it as a subprocess)
"""
from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

import tools
from zabbix_api import ZabbixClient, ZabbixError

server = MCPServer("zabbix")
_client: ZabbixClient | None = None


def client() -> ZabbixClient:
    global _client
    if _client is None:
        _client = ZabbixClient(
            os.environ.get("ZABBIX_URL", "http://127.0.0.1:8080/api_jsonrpc.php"),
            os.environ.get("ZABBIX_API_TOKEN", ""),
            float(os.environ.get("ZABBIX_TIMEOUT_S", "10")),
        )
    return _client


async def _run(coro_fn, *args, **kwargs) -> str:
    try:
        return await coro_fn(client(), *args, **kwargs)
    except ZabbixError as e:
        raise ToolError(str(e)) from None


@server.tool()
async def get_problems(severity_min: int = 0, host: str | None = None, limit: int = 20) -> str:
    """List current Zabbix problems, newest first.

    severity_min: 0 Not classified .. 5 Disaster (default 0 = all).
    host: technical host name to filter by (optional).
    limit: max problems to return (default 20, max 100).
    Returns JSON: {count, limit, problems: [{eventid, name, severity, since, host, acknowledged}]}.
    """
    return await _run(tools.get_problems, severity_min=severity_min, host=host, limit=limit)


@server.tool()
async def get_host_status(host: str = "Zabbix server") -> str:
    """Show whether a monitored host is reachable: agent availability (passive and active),
    interfaces, maintenance and number of open problems.

    host: technical host name (default "Zabbix server").
    Returns JSON: {host, monitored, in_maintenance, agent_passive, agent_active, interfaces, open_problems}.
    """
    return await _run(tools.get_host_status, host=host)


@server.tool()
async def get_item_history(host: str, key: str, time_from: str | None = None,
                           time_till: str | None = None, limit: int = 50) -> str:
    """Read stored values of one item, newest first.

    host: technical host name, e.g. "Zabbix server".
    key: item key, exact (e.g. "log[/host/var/log/syslog,,,,skip]") or a unique part of it.
    time_from / time_till: ISO8601 (e.g. "2026-12-15T08:00:00+09:00"). Default: last 60 minutes.
      The range may not exceed 24 hours.
    limit: max values (default 50, max 500). "truncated": true means more values exist.
    Returns JSON: {item, from, till, count, limit, truncated, values: [{clock, value}]}.
    Secrets in values (password=, token=, Bearer ...) are masked.
    """
    return await _run(tools.get_item_history, host=host, key=key, time_from=time_from,
                      time_till=time_till, limit=limit)


if __name__ == "__main__":
    server.run()  # stdio transport
