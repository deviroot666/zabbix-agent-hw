"""G4 check: start the logs MCP server over stdio, list its tools, call each, try bad inputs.

Run on the server: .venv/bin/python scripts/logs_smoke.py [--expect-masked TEXT] [--expect-match TEXT]
  --expect-masked TEXT  a secret written into a log beforehand; it must not appear in any result
  --expect-match TEXT   a text that search_log on "testapp" must find (e.g. "batch failed")
No Claude API calls, no writes. The MCP process gets an empty environment (it needs no secrets).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402


async def main(expect_masked: str | None, expect_match: str | None) -> int:
    params = StdioServerParameters(command=sys.executable,
                                   args=[str(REPO_ROOT / "mcp" / "logs" / "server.py")], env={})
    calls = [  # (tool, args, expect_error)
        ("list_logs", {}, False),
        ("tail_log", {"name": "testapp", "lines": 5}, False),
        ("tail_log", {"name": "syslog", "lines": 3}, False),
        ("tail_log", {"name": "deploy", "lines": 5}, False),
        ("search_log", {"name": "testapp", "query": expect_match or "STARTUP", "max_matches": 5}, False),
        ("tail_log", {"name": "testapp", "lines": 100_000}, False),   # clamped to 500
        ("tail_log", {"name": "/etc/shadow"}, True),
        ("tail_log", {"name": "../../etc/passwd"}, True),
        ("tail_log", {"name": "auth"}, True),
        ("search_log", {"name": "testapp", "query": "x" * 101}, True),
    ]
    failures, all_text = 0, []
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            names = sorted(t.name for t in (await s.list_tools()).tools)
            print("tools:", names)
            if names != ["list_logs", "search_log", "tail_log"]:
                failures += 1
            for name, args, expect_error in calls:
                r = await s.call_tool(name, args)
                text = "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")
                all_text.append(text)
                ok = bool(r.is_error) == expect_error
                if ok and not r.is_error and name == "tail_log" and args.get("lines") == 100_000:
                    ok = json.loads(text)["requested"] == 500
                if ok and not r.is_error and name == "search_log" and expect_match:
                    ok = json.loads(text)["match_count"] > 0
                failures += 0 if ok else 1
                shown = {k: v for k, v in args.items() if k != "query"} | (
                    {"query": args["query"][:20]} if "query" in args else {})
                print(f"\n== {name} {shown} -> {'error' if r.is_error else 'ok'} [{'PASS' if ok else 'FAIL'}]")
                print(text[:1500])
    if expect_masked:
        leaked = any(expect_masked in t for t in all_text)
        print(f"\n== masking of planted secret: {'LEAKED [FAIL]' if leaked else 'masked [PASS]'}")
        failures += int(leaked)
    print(f"\nRESULT {'PASS' if failures == 0 else f'FAIL ({failures})'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--expect-masked")
    ap.add_argument("--expect-match")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.expect_masked, a.expect_match)))
