"""G2 check: start the zabbix MCP server over stdio, list its tools, call each once.

Run on the server: .venv/bin/python scripts/mcp_smoke.py
Prints tool results (JSON). No Claude API calls, no writes.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "agents"))

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

from common.envfile import load_env  # noqa: E402

LOG_KEY = "log[/host/var/log/syslog,,,,skip]"


async def main() -> int:
    env = load_env()
    mcp_env = {k: env[k] for k in ("ZABBIX_URL", "ZABBIX_API_TOKEN", "ZABBIX_TIMEOUT_S", "DISPLAY_TZ") if k in env}
    params = StdioServerParameters(command=sys.executable,
                                   args=[str(REPO_ROOT / "mcp" / "zabbix" / "server.py")], env=mcp_env)
    now = datetime.now(ZoneInfo("Asia/Seoul")).replace(microsecond=0)
    calls = [
        ("get_host_status", {}),
        ("get_problems", {}),
        ("get_item_history", {"host": "Zabbix server", "key": LOG_KEY,
                              "time_from": (now - timedelta(hours=23, minutes=59)).isoformat(),
                              "time_till": now.isoformat(), "limit": 5}),
        # negative cases: limit is clamped, bad host and too long range are tool errors
        ("get_item_history", {"host": "Zabbix server", "key": LOG_KEY, "limit": 10_000}),
        ("get_host_status", {"host": "no-such-host"}),
        ("get_item_history", {"host": "Zabbix server", "key": LOG_KEY,
                              "time_from": (now - timedelta(hours=48)).isoformat()}),
    ]
    failures = 0
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            names = [t.name for t in (await s.list_tools()).tools]
            print("tools:", names)
            if sorted(names) != ["get_host_status", "get_item_history", "get_problems"]:
                failures += 1
            for i, (name, args) in enumerate(calls):
                r = await s.call_tool(name, args)
                text = "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")
                expect_error = i >= 4
                ok = bool(r.is_error) == expect_error
                if i == 3 and not r.is_error:
                    ok = json.loads(text)["limit"] == 500
                failures += 0 if ok else 1
                print(f"\n== {name} {args} -> {'error' if r.is_error else 'ok'} [{'PASS' if ok else 'FAIL'}]")
                print(text[:1500])
    print(f"\nRESULT: {'PASS' if failures == 0 else f'FAIL ({failures})'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
