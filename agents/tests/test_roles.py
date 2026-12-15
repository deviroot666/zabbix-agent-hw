from types import SimpleNamespace as NS

import pytest

from common.budget import ScenarioBudget
from common.roles import ROLES, model_for, select_tools

ALL_TOOLS = {
    "zabbix": ["get_problems", "get_host_status", "get_item_history"],
    "logs": ["list_logs", "tail_log", "search_log"],
    "deploy": ["current_version", "deploy", "rollback", "promote_candidate"],
    "fix": ["read_source", "submit_patch", "run_tests", "decline_patch", "get_patch", "get_test_result"],
    "board": ["post_event", "get_events", "write_verdict"],
}


def listed(servers):
    return {s: [NS(name=n) for n in ALL_TOOLS[s]] for s in servers}


def test_role_table_matches_spec():
    assert ROLES["deploy"].servers == ("deploy", "board")
    assert ROLES["zabbix"].servers == ("zabbix", "board")
    assert ROLES["dev"].servers == ("logs", "board")
    assert ROLES["chief"].servers == ("board",)
    assert "write_verdict" not in ROLES["deploy"].tools | ROLES["zabbix"].tools | ROLES["dev"].tools
    assert ROLES["chief"].tools == {"get_events", "write_verdict"}  # no post_event for the chief


@pytest.mark.parametrize("role, expected", [
    ("deploy", {"current_version", "deploy", "rollback", "promote_candidate", "post_event", "get_events"}),
    ("fixer", {"read_source", "submit_patch", "run_tests", "decline_patch", "post_event", "get_events"}),
    ("review", {"read_source", "get_patch", "get_test_result", "post_event", "get_events"}),
    ("zabbix", {"get_problems", "get_host_status", "get_item_history", "post_event", "get_events"}),
    ("dev", {"list_logs", "tail_log", "search_log", "post_event", "get_events"}),
    ("chief", {"get_events", "write_verdict"}),
])
def test_select_tools_keeps_only_role_tools(role, expected):
    r = ROLES[role]
    assert set(select_tools(r, listed(r.servers))) == expected


def test_server_outside_role_is_an_error():
    with pytest.raises(RuntimeError, match="not allowed"):
        select_tools(ROLES["zabbix"], listed(("zabbix", "board", "logs")))
    with pytest.raises(RuntimeError, match="not allowed"):
        select_tools(ROLES["dev"], listed(("logs", "board", "zabbix")))


def test_models():
    env = {}
    assert model_for(ROLES["dev"], env) == ("claude-haiku-5-5", "low")
    assert model_for(ROLES["chief"], env) == ("claude-sonnet-5-5", "medium")


def test_prompts_load():
    for r in ROLES.values():
        assert len(r.prompt) > 200


def test_budget_reserves_calls_for_the_chief():
    b = ScenarioBudget(max_api_calls=5, chief_reserve=2, max_input_tokens=10_000)
    u = NS(input_tokens=100, output_tokens=10, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    for _ in range(3):
        assert b.refusal(chief=False) is None
        b.record("dev", "claude-haiku-5-5", u)
    assert "limit" in b.refusal(chief=False)
    assert b.refusal(chief=True) is None
    b.record("chief", "claude-sonnet-5-5", u)
    b.record("chief", "claude-opus-4-8", u)
    assert b.refusal(chief=True) is not None
    assert b.by_role["chief"]["models"] == ["claude-sonnet-5-5", "claude-opus-4-8"]


def test_budget_token_limit_for_workers():
    b = ScenarioBudget(max_api_calls=30, chief_reserve=4, max_input_tokens=1000)
    b.record("zabbix", "m", NS(input_tokens=600, output_tokens=1, cache_read_input_tokens=500,
                               cache_creation_input_tokens=0))
    assert "token" in b.refusal(chief=False) and b.refusal(chief=True) is None
