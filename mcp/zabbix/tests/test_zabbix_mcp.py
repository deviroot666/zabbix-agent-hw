import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

import tools
from zabbix_api import ZabbixClient, ZabbixError

URL = "http://zabbix.test/api_jsonrpc.php"


def run(coro):
    return asyncio.run(coro)


# ---------- ZabbixClient ----------

def make_client(handler, timeout_s=10.0):
    return ZabbixClient(URL, "secret-token", timeout_s, transport=httpx.MockTransport(handler))


def test_non_get_method_is_blocked_before_any_request():
    called = []
    c = make_client(lambda req: called.append(req) or httpx.Response(200, json={"result": []}))
    with pytest.raises(ZabbixError, match="not allowed"):
        run(c.call("host.update", {}))
    with pytest.raises(ZabbixError, match="not allowed"):
        run(c.call("user.get", {}))
    assert called == []


def test_bearer_header_and_body():
    seen = {}

    def handler(req):
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": [], "id": 1})

    run(make_client(handler).call("host.get", {"output": ["hostid"]}))
    assert seen["auth"] == "Bearer secret-token"
    assert seen["body"]["method"] == "host.get"
    assert "auth" not in seen["body"]


def test_timeout_becomes_zabbix_error():
    def handler(req):
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(ZabbixError, match="timeout"):
        run(make_client(handler).call("host.get", {}))


def test_api_error_message_does_not_leak_token():
    def handler(req):
        return httpx.Response(200, json={"error": {"code": -32500, "message": "No permissions", "data": "x"}})

    with pytest.raises(ZabbixError) as e:
        run(make_client(handler).call("host.get", {}))
    assert "No permissions" in str(e.value)
    assert "secret-token" not in str(e.value)


def test_missing_token_fails_early():
    with pytest.raises(ZabbixError, match="ZABBIX_API_TOKEN"):
        ZabbixClient(URL, "")


# ---------- helpers ----------

def test_clamp():
    assert tools.clamp(10_000, 1, 500) == 500
    assert tools.clamp(-5, 1, 500) == 1


def test_time_range_default_and_limits():
    now = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
    f, t = tools.parse_time_range(None, None, now=now)
    assert t - f == 3600
    with pytest.raises(ZabbixError, match="too long"):
        tools.parse_time_range("2026-12-13T00:00:00+09:00", "2026-12-15T00:00:00+09:00")
    with pytest.raises(ZabbixError, match="earlier"):
        tools.parse_time_range("2026-12-15T02:00:00+09:00", "2026-12-15T01:00:00+09:00")
    with pytest.raises(ZabbixError, match="invalid time"):
        tools.parse_time_range("yesterday", None)


def test_mask():
    s = tools.mask("login password=hunter2 token: abc Authorization: Bearer xyz sk-ant-abc_123")
    assert "hunter2" not in s and "abc " not in s and "xyz" not in s and "sk-ant-abc_123" not in s


# ---------- tools with a fake client ----------

class FakeClient:
    def __init__(self, responses):
        self.responses = responses  # method -> list of results (popped in order)
        self.calls = []

    async def call(self, method, params):
        self.calls.append((method, params))
        return self.responses[method].pop(0)


def test_get_item_history_clamps_limit_and_reports_truncation():
    rows = [{"clock": str(1765756000 - i), "value": f"line {i} password=x"} for i in range(501)]
    fake = FakeClient({
        "host.get": [[{"hostid": "1"}]],
        "item.get": [[{"itemid": "9", "name": "syslog", "key_": "log[a]", "value_type": "2", "units": ""}]],
        "history.get": [rows],
    })
    out = json.loads(run(tools.get_item_history(fake, "Zabbix server", "log[a]", limit=10_000)))
    hist_params = [p for m, p in fake.calls if m == "history.get"][0]
    assert hist_params["limit"] == 501 and hist_params["history"] == 2
    assert out["count"] == 500 and out["truncated"] is True and out["limit"] == 500
    assert "password=x" not in out["values"][0]["value"]


def test_get_problems_maps_hosts_and_severity():
    fake = FakeClient({
        "problem.get": [[{"eventid": "5", "objectid": "77", "name": "High CPU", "severity": "4",
                          "clock": "1765756000", "acknowledged": "0"}]],
        "trigger.get": [[{"triggerid": "77", "hosts": [{"host": "Zabbix server"}]}]],
    })
    out = json.loads(run(tools.get_problems(fake, severity_min=9, limit=1000)))
    params = fake.calls[0][1]
    assert params["severities"] == [5] and params["limit"] == 100
    assert out["problems"][0]["host"] == "Zabbix server"
    assert out["problems"][0]["severity"] == "High"


def test_get_host_status_unknown_host():
    fake = FakeClient({"host.get": [[]]})
    with pytest.raises(ZabbixError, match="not found"):
        run(tools.get_host_status(fake, "nope"))
