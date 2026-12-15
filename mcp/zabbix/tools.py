"""Logic of the three read-only tools. Kept apart from the MCP layer so tests can
call it with a fake client."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from zabbix_api import ZabbixError

SEVERITY = ["Not classified", "Information", "Warning", "Average", "High", "Disaster"]
AVAILABILITY = {"0": "unknown", "1": "available", "2": "unavailable"}
INTERFACE_TYPE = {"1": "agent", "2": "snmp", "3": "ipmi", "4": "jmx"}
VALUE_TYPE = {"0": "float", "1": "character", "2": "log", "3": "unsigned", "4": "text"}

PROBLEMS_DEFAULT, PROBLEMS_MAX = 20, 100
HISTORY_DEFAULT, HISTORY_MAX = 50, 500
HISTORY_DEFAULT_MINUTES = 60
HISTORY_MAX_HOURS = 24
VALUE_MAX_CHARS = 1000

_MASK_PATTERNS = [
    (re.compile(r"(?i)(authorization:\s*bearer\s+)\S+"), r"\1****"),
    (re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key)(\s*[=:]\s*)\S+"), r"\1\2****"),
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]+"), "sk-ant-****"),
]


def display_tz() -> ZoneInfo:
    return ZoneInfo(os.environ.get("DISPLAY_TZ", "Asia/Seoul"))


def clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(value)))


def to_iso(clock: str | int) -> str:
    return datetime.fromtimestamp(int(clock), tz=display_tz()).isoformat(timespec="seconds")


def mask(text: str) -> str:
    for pat, repl in _MASK_PATTERNS:
        text = pat.sub(repl, text)
    return text


def parse_time_range(
    time_from: str | None, time_till: str | None, now: datetime | None = None
) -> tuple[int, int]:
    """ISO8601 strings -> unix seconds. Defaults to the last 60 minutes.
    Naive times are read in DISPLAY_TZ. The range may not exceed 24 hours."""
    now = now or datetime.now(timezone.utc)

    def parse(s: str) -> datetime:
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            raise ZabbixError(f"invalid time (use ISO8601, e.g. 2026-12-15T08:00:00+09:00): {s}") from None
        return dt if dt.tzinfo else dt.replace(tzinfo=display_tz())

    till = parse(time_till) if time_till else now
    since = parse(time_from) if time_from else till - timedelta(minutes=HISTORY_DEFAULT_MINUTES)
    if since >= till:
        raise ZabbixError("time_from must be earlier than time_till")
    if till - since > timedelta(hours=HISTORY_MAX_HOURS):
        raise ZabbixError(f"time range too long (max {HISTORY_MAX_HOURS}h)")
    return int(since.timestamp()), int(till.timestamp())


def dumps(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False)


async def _host_id(client, host: str) -> str:
    hosts = await client.call("host.get", {"output": ["hostid"], "filter": {"host": [host]}})
    if not hosts:
        raise ZabbixError(f"host not found or no permission: {host}")
    return hosts[0]["hostid"]


async def get_problems(client, severity_min: int = 0, host: str | None = None,
                       limit: int = PROBLEMS_DEFAULT) -> str:
    severity_min = clamp(severity_min, 0, 5)
    limit = clamp(limit, 1, PROBLEMS_MAX)
    params = {
        "output": ["eventid", "objectid", "name", "severity", "clock", "acknowledged"],
        "source": 0,
        "object": 0,
        "severities": list(range(severity_min, 6)),
        "sortfield": ["eventid"],
        "sortorder": "DESC",
        "limit": limit,
    }
    if host:
        params["hostids"] = [await _host_id(client, host)]
    problems = await client.call("problem.get", params)

    hosts_by_trigger: dict[str, str] = {}
    trigger_ids = sorted({p["objectid"] for p in problems})
    if trigger_ids:
        triggers = await client.call(
            "trigger.get",
            {"output": ["triggerid"], "triggerids": trigger_ids, "selectHosts": ["host"]},
        )
        for t in triggers:
            hosts_by_trigger[t["triggerid"]] = ", ".join(h["host"] for h in t.get("hosts", []))

    return dumps({
        "count": len(problems),
        "limit": limit,
        "problems": [
            {
                "eventid": p["eventid"],
                "name": p["name"],
                "severity": SEVERITY[int(p["severity"])],
                "since": to_iso(p["clock"]),
                "host": hosts_by_trigger.get(p["objectid"], "unknown"),
                "acknowledged": p["acknowledged"] == "1",
            }
            for p in problems
        ],
    })


async def get_host_status(client, host: str = "Zabbix server") -> str:
    base_output = ["hostid", "host", "name", "status", "maintenance_status"]
    params = {
        "output": base_output + ["active_available"],
        "filter": {"host": [host]},
        "selectInterfaces": ["type", "ip", "dns", "port", "useip", "available", "error"],
    }
    try:
        hosts = await client.call("host.get", params)
    except ZabbixError as e:
        # active_available may not be an accepted output field; retry without it
        if "output" not in str(e):
            raise
        params["output"] = base_output
        hosts = await client.call("host.get", params)
    if not hosts:
        raise ZabbixError(f"host not found or no permission: {host}")
    h = hosts[0]
    open_problems = await client.call(
        "problem.get", {"hostids": [h["hostid"]], "countOutput": True}
    )
    agent_ifaces = [i for i in h.get("interfaces", []) if i["type"] == "1"]
    return dumps({
        "host": h["host"],
        "monitored": h["status"] == "0",
        "in_maintenance": h.get("maintenance_status") == "1",
        "agent_passive": AVAILABILITY.get(agent_ifaces[0]["available"], "unknown") if agent_ifaces else "no agent interface",
        "agent_active": AVAILABILITY.get(str(h["active_available"]), "unknown") if "active_available" in h else "unknown",
        "interfaces": [
            {
                "type": INTERFACE_TYPE.get(i["type"], i["type"]),
                "address": i["dns"] if i["useip"] == "0" else i["ip"],
                "port": i["port"],
                "available": AVAILABILITY.get(i["available"], i["available"]),
                "error": i.get("error") or None,
            }
            for i in h.get("interfaces", [])
        ],
        "open_problems": int(open_problems),
    })


async def get_item_history(client, host: str, key: str, time_from: str | None = None,
                           time_till: str | None = None, limit: int = HISTORY_DEFAULT) -> str:
    limit = clamp(limit, 1, HISTORY_MAX)
    t_from, t_till = parse_time_range(time_from, time_till)
    hostid = await _host_id(client, host)
    out = ["itemid", "name", "key_", "value_type", "units"]
    items = await client.call("item.get", {"output": out, "hostids": [hostid], "filter": {"key_": key}})
    if not items:
        items = await client.call(
            "item.get", {"output": out, "hostids": [hostid], "search": {"key_": key}, "limit": 6}
        )
        if not items:
            raise ZabbixError(f"no item matching key: {key}")
        if len(items) > 1:
            raise ZabbixError(
                "several items match, use an exact key: " + ", ".join(i["key_"] for i in items[:5])
            )
    item = items[0]
    if item["value_type"] not in VALUE_TYPE:
        raise ZabbixError(f"unsupported value type {item['value_type']} (binary items are not returned)")

    rows = await client.call("history.get", {
        "output": ["clock", "value"],
        "history": int(item["value_type"]),
        "itemids": [item["itemid"]],
        "time_from": t_from,
        "time_till": t_till,
        "sortfield": "clock",
        "sortorder": "DESC",
        "limit": limit + 1,  # one extra row tells us whether the result was cut
    })
    truncated = len(rows) > limit
    rows = rows[:limit]
    return dumps({
        "item": {
            "itemid": item["itemid"],
            "name": item["name"],
            "key": item["key_"],
            "value_type": VALUE_TYPE[item["value_type"]],
            "units": item.get("units", ""),
        },
        "from": to_iso(t_from),
        "till": to_iso(t_till),
        "count": len(rows),
        "limit": limit,
        "truncated": truncated,
        "values": [
            {"clock": to_iso(r["clock"]), "value": mask(str(r["value"]))[:VALUE_MAX_CHARS]}
            for r in rows
        ],
    })
