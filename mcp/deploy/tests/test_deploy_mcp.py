import json
import subprocess

import pytest

from deploy_tools import DeployError, DeployTools
from deploy import Deployer


class FakeDocker:
    def __init__(self, running="v1"):
        self.running, self.calls = running, []

    def __call__(self, cmd, extra_env):
        self.calls.append(cmd)
        ok = lambda out="": subprocess.CompletedProcess(cmd, 0, out, "")
        if cmd[:2] == ["docker", "inspect"]:
            return ok(f"testapp:{self.running} running\n")
        if cmd[:3] == ["docker", "image", "inspect"]:
            return ok("sha256:x")
        if cmd[:2] == ["docker", "compose"]:
            self.running = extra_env["TESTAPP_VERSION"]
            return ok()
        if cmd[:2] == ["docker", "exec"]:
            return ok("200\n")
        raise AssertionError(cmd)


@pytest.fixture
def tools(tmp_path):
    d = Deployer(FakeDocker(), tmp_path / "h.jsonl", sleep=lambda s: None, fault_file=tmp_path / "fault")
    return DeployTools(d)


def test_deploy_current_rollback(tools):
    assert json.loads(tools.current_version())["version"] == "v1"
    rec = json.loads(tools.deploy("v2"))
    assert rec["to"] == "v2" and rec["result"] == "started"
    cur = json.loads(tools.current_version())
    assert cur["version"] == "v2" and cur["last_action"]["to"] == "v2"
    rb = json.loads(tools.rollback())
    assert rb["action"] == "rollback" and rb["to"] == "v1"


@pytest.mark.parametrize("bad", ["v5", "latest", "v1;id", "", "v3-fix-abcdef"])
def test_only_allowed_versions(tools, bad):
    with pytest.raises(DeployError):
        tools.deploy(bad)


def test_server_exposes_no_fault_parameter():
    import inspect, pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / "server.py").read_text(encoding="utf-8")
    assert "fault" not in src.split('if __name__')[0].split("server = MCPServer")[1].lower()
    assert inspect.signature(DeployTools.deploy).parameters.keys() == {"self", "version"}
