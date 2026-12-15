import os
import sys

import pytest

from common.envfile import OVERRIDABLE, load_env


def write_env(tmp_path, text, mode=0o600):
    p = tmp_path / ".env"
    p.write_text(text, encoding="utf-8")
    os.chmod(p, mode)
    return p


def test_allowed_override_applies_even_when_key_not_in_file(tmp_path):
    p = write_env(tmp_path, "ANTHROPIC_API_KEY=file-key\n")
    v = load_env(p, environ={"AGENT_MAX_API_CALLS": "1", "ZABBIX_URL": "http://x/api_jsonrpc.php"})
    assert v["AGENT_MAX_API_CALLS"] == "1"
    assert v["ZABBIX_URL"] == "http://x/api_jsonrpc.php"


def test_allowed_override_wins_over_file(tmp_path):
    p = write_env(tmp_path, "AGENT_MODEL=from-file\n")
    assert load_env(p, environ={"AGENT_MODEL": "from-env"})["AGENT_MODEL"] == "from-env"


def test_other_variables_are_ignored(tmp_path):
    p = write_env(tmp_path, "ANTHROPIC_API_KEY=file-key\nZABBIX_API_TOKEN=file-token\n")
    v = load_env(p, environ={"ANTHROPIC_API_KEY": "env-key", "ZABBIX_API_TOKEN": "env-token",
                             "AGENT_EFFORT": "max", "PATH": "/bin"})
    assert v["ANTHROPIC_API_KEY"] == "file-key"
    assert v["ZABBIX_API_TOKEN"] == "file-token"
    assert "AGENT_EFFORT" not in v and "PATH" not in v


def test_allow_list_is_exactly_the_agreed_names():
    assert OVERRIDABLE == {"AGENT_MODEL", "AGENT_MAX_API_CALLS", "AGENT_MAX_TOOL_CALLS",
                           "DISPLAY_TZ", "ZABBIX_URL"}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_rejects_group_or_world_readable_file(tmp_path):
    p = write_env(tmp_path, "X=1\n", mode=0o644)
    with pytest.raises(SystemExit):
        load_env(p, environ={})
