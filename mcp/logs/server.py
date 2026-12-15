"""logs MCP server (stdio, read-only, files only, no docker socket).

Run: python mcp/logs/server.py   (an MCP client starts it as a subprocess)
"""
from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from logfiles import LogError, LogRegistry

server = MCPServer("logs")
registry = LogRegistry()


def _run(fn, *args, **kwargs) -> str:
    try:
        return fn(*args, **kwargs)
    except LogError as e:
        raise ToolError(str(e)) from None


@server.tool()
def list_logs() -> str:
    """List the logs this server may read (by name), with file size, modification time and
    whether a rotated file exists. Names: syslog, testapp, deploy."""
    return _run(registry.list_logs)


@server.tool()
def tail_log(name: str, lines: int = 50) -> str:
    """Return the last lines of a log.

    name: one of the names from list_logs (e.g. "testapp", "syslog", "deploy"). Paths are not accepted.
    lines: default 50, max 500.
    Returns JSON: {name, file, requested, count, truncated, lines: [...]}. Secrets and public IPs are masked.
    """
    return _run(registry.tail_log, name, lines)


@server.tool()
def search_log(name: str, query: str, level: str | None = None, max_matches: int = 50,
               include_rotated: bool = False) -> str:
    """Find lines containing a plain text (case-insensitive, not a regex) in a log.

    name: a name from list_logs. query: 1..100 characters.
    level: optional ERROR / WARNING / WARN / INFO / CRITICAL, matched as a separate word.
    max_matches: default 50, max 200 (the most recent matches are kept).
    include_rotated: also search the previous (rotated) file.
    Only the last 2 MB of each file is scanned.
    Returns JSON: {name, files, query, level, scanned_bytes, match_count, returned, truncated, matches: [{file, line}]}.
    """
    return _run(registry.search_log, name, query, level, max_matches, include_rotated)


if __name__ == "__main__":
    server.run()  # stdio transport
