"""Runner with a fake Claude client and the real MCP servers (started as subprocesses)."""
import asyncio
import json
import secrets
from types import SimpleNamespace as NS

import pytest

import common.usage_log as usage_log
from common.budget import ScenarioBudget
from common.runner import run_agent


def usage(i=100, o=10, iterations=None):
    return NS(input_tokens=i, output_tokens=o, cache_read_input_tokens=0, cache_creation_input_tokens=0,
              iterations=iterations)


def tool_use(name, inp, id_):
    return NS(type="tool_use", name=name, input=inp, id=id_)


class FakeAPI:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    async def create(self, **kw):
        self.calls.append(kw)
        return self.responses.pop(0)


@pytest.fixture(autouse=True)
def tmp_usage(tmp_path, monkeypatch):
    monkeypatch.setattr(usage_log, "LOG_DIR", tmp_path)
    monkeypatch.setattr(usage_log, "LOG_PATH", tmp_path / "usage.jsonl")
    yield tmp_path / "usage.jsonl"
    # the board server subprocess writes to <repo>/var/board; remove this test's files
    for f in (usage_log.REPO_ROOT / "var" / "board").glob("test-*.jsonl"):
        f.unlink()


def run(coro):
    return asyncio.run(coro)


def test_disallowed_tool_is_refused_and_not_run(tmp_usage):
    api = FakeAPI([
        NS(model="claude-haiku-5-5", stop_reason="tool_use", usage=usage(), stop_details=None,
           content=[tool_use("search_log", {"name": "testapp", "query": "x"}, "t1"),
                    tool_use("get_events", {}, "t2")]),
        NS(model="claude-haiku-5-5", stop_reason="end_turn", usage=usage(), stop_details=None,
           content=[NS(type="text", text="끝")]),
    ])
    claude = NS(messages=api)
    run_id = "test-" + secrets.token_hex(3)
    res = run(run_agent("zabbix", "관찰하라", run_id=run_id, env={}, budget=ScenarioBudget(), claude=claude))
    assert res.outcome == "done" and res.tool_calls == 1 and res.api_calls == 2
    offered = {t["name"] for t in api.calls[0]["tools"]}
    assert offered == {"get_problems", "get_host_status", "get_item_history", "post_event", "get_events"}
    results = api.calls[1]["messages"][-1]["content"]
    refused = [r for r in results if r["tool_use_id"] == "t1"][0]
    assert refused["is_error"] and "not available" in refused["content"]
    ok = [r for r in results if r["tool_use_id"] == "t2"][0]
    assert not ok["is_error"] and json.loads(ok["content"])["count"] == 0


def test_chief_uses_fallback_and_logs_served_model(tmp_usage):
    api = FakeAPI([
        NS(model="claude-opus-4-8", stop_reason="end_turn", stop_details=None,
           usage=usage(iterations=[NS(type="message", model="claude-sonnet-5-5", input_tokens=50, output_tokens=0),
                                   NS(type="fallback_message", model="claude-opus-4-8", input_tokens=100,
                                      output_tokens=10)]),
           content=[NS(type="text", text="ok")]),
    ])
    claude = NS(beta=NS(messages=api))
    budget = ScenarioBudget()
    res = run(run_agent("chief", "평가하라", run_id="test-" + secrets.token_hex(3), env={}, budget=budget,
                        claude=claude))
    kw = api.calls[0]
    assert kw["model"] == "claude-sonnet-5-5" and kw["fallbacks"] == "default"
    assert kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert res.served_models == ["claude-opus-4-8"]
    call = [json.loads(l) for l in tmp_usage.read_text(encoding="utf-8").splitlines()][0]
    assert call["model"] == "claude-sonnet-5-5" and call["served_model"] == "claude-opus-4-8"
    assert call["fallback"] is True and call["iterations"][1]["type"] == "fallback_message"
    assert budget.by_role["chief"]["models"] == ["claude-opus-4-8"]


def test_budget_stops_before_calling(tmp_usage):
    api = FakeAPI([])
    b = ScenarioBudget(max_api_calls=4, chief_reserve=4)
    res = run(run_agent("dev", "진단하라", run_id="test-" + secrets.token_hex(3), env={}, budget=b,
                        claude=NS(messages=api)))
    assert res.outcome.startswith("budget") and api.calls == []


def test_last_allowed_call_does_not_run_tools(tmp_usage):
    from common.roles import ROLES
    n = ROLES["dev"].max_api_calls
    resp = NS(model="claude-haiku-5-5", stop_reason="tool_use", usage=usage(), stop_details=None,
              content=[tool_use("list_logs", {}, "x")])
    api = FakeAPI([resp] * n)
    res = run(run_agent("dev", "진단하라", run_id="test-" + secrets.token_hex(3), env={}, budget=ScenarioBudget(),
                        claude=NS(messages=api)))
    assert res.outcome == "limit: max API calls reached" and res.api_calls == n
    assert res.tool_calls == n - 1
