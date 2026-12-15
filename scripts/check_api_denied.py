"""Read-only permission check for the mcp-reader token.

Sends two *read* methods that are NOT in the role's allow list (hostgroup.get, user.get)
and one that is (host.get). Expected: the first two are denied, host.get works.
No write method is ever sent. Bypasses the MCP client guard on purpose (raw httpx).
Run on the server: .venv/bin/python scripts/check_api_denied.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents"))
from common.envfile import load_env  # noqa: E402

CASES = [("hostgroup.get", False), ("user.get", False), ("host.get", True)]


def main() -> int:
    env = load_env()
    url = env.get("ZABBIX_URL", "http://127.0.0.1:8080/api_jsonrpc.php")
    headers = {"Authorization": f"Bearer {env['ZABBIX_API_TOKEN']}", "Content-Type": "application/json-rpc"}
    failures = 0
    for i, (method, should_work) in enumerate(CASES, 1):
        body = {"jsonrpc": "2.0", "method": method, "params": {"output": "extend", "limit": 1}, "id": i}
        data = httpx.post(url, json=body, headers=headers, timeout=10).json()
        worked = "result" in data
        detail = "ok" if worked else f"{data['error'].get('message')} / {data['error'].get('data')}"
        ok = worked == should_work
        failures += 0 if ok else 1
        print(f"{method:15s} expected={'allowed' if should_work else 'denied':8s} got={detail} [{'PASS' if ok else 'FAIL'}]")
    print("RESULT:", "PASS" if failures == 0 else f"FAIL ({failures})")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
