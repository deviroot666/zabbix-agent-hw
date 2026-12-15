import json
import subprocess

import pytest

import deploy
from deploy import Deployer, DeployError


class FakeDocker:
    """Simulates the docker CLI: images that exist, one container state."""

    def __init__(self, images=("v1", "v2"), running=None, health="200"):
        self.images, self.running, self.health = set(images), running, health
        self.calls = []

    def __call__(self, cmd, extra_env):
        self.calls.append((cmd, extra_env))
        ok = lambda out="": subprocess.CompletedProcess(cmd, 0, out, "")
        if cmd[:2] == ["docker", "inspect"]:
            if self.running is None:
                return subprocess.CompletedProcess(cmd, 1, "", "no such container")
            return ok(f"testapp:{self.running} running\n")
        if cmd[:3] == ["docker", "image", "inspect"]:
            v = cmd[-1].split(":")[1]
            return ok("sha256:x") if v in self.images else subprocess.CompletedProcess(cmd, 1, "", "no image")
        if cmd[:2] == ["docker", "compose"]:
            self.running = extra_env["TESTAPP_VERSION"]
            return ok()
        if cmd[:2] == ["docker", "exec"]:
            return ok(self.health + "\n")
        raise AssertionError(f"unexpected command {cmd}")


@pytest.fixture
def hist(tmp_path, monkeypatch):
    monkeypatch.setattr(deploy, "FAULT_FILE", tmp_path / "var" / "testapp_fault")
    return tmp_path / "var" / "deploy_history.jsonl"


@pytest.mark.parametrize("bad", ["v5", "v3-fix-abcdef", "V1", "v1 ", "v1; rm -rf /", "../v1", "", "latest"])
def test_only_allowed_versions(bad, hist):
    fake = FakeDocker()
    with pytest.raises(DeployError):
        Deployer(fake, hist, sleep=lambda s: None).deploy(bad)
    assert fake.calls == []  # rejected before any command


def test_deploy_runs_fixed_compose_project_without_shell(hist):
    fake = FakeDocker(running="v1")
    rec = Deployer(fake, hist, sleep=lambda s: None).deploy("v2")
    compose = [c for c in fake.calls if c[0][:2] == ["docker", "compose"]][0]
    assert compose[0] == ["docker", "compose", "-f", str(deploy.COMPOSE_FILE), "-p", "testapp", "up", "-d"]
    assert compose[1] == {"TESTAPP_VERSION": "v2", "TESTAPP_FAULT": "config"}
    assert rec["from"] == "v1" and rec["to"] == "v2" and rec["result"] == "started" and rec["health_status"] == 200
    line = json.loads(hist.read_text(encoding="utf-8").splitlines()[-1])
    assert line == rec


def test_missing_image_recorded_as_failed(hist):
    fake = FakeDocker(images=("v1",), running="v1")
    rec = Deployer(fake, hist, sleep=lambda s: None).deploy("v2")
    assert rec["result"] == "failed" and "not built" in rec["detail"]
    assert not any(c[0][:2] == ["docker", "compose"] for c in fake.calls)


def test_rollback_goes_to_previous_successful_version(hist):
    fake = FakeDocker(running=None)
    d = Deployer(fake, hist, sleep=lambda s: None)
    d.deploy("v1")
    fake.health = "503"
    d.deploy("v2")
    rec = d.rollback()
    assert rec["action"] == "rollback" and rec["from"] == "v2" and rec["to"] == "v1"
    assert [r["to"] for r in d.history_records()] == ["v1", "v2", "v1"]


def test_rollback_without_history(hist):
    with pytest.raises(DeployError, match="no earlier"):
        Deployer(FakeDocker(running="v1"), hist, sleep=lambda s: None).rollback()


def test_fault_comes_from_orchestrator_file_and_is_not_recorded(hist):
    fault_file = hist.parent / "testapp_fault"
    fault_file.parent.mkdir(parents=True)
    fault_file.write_text("batch\n", encoding="utf-8")
    fake = FakeDocker(running="v1")
    rec = Deployer(fake, hist, sleep=lambda s: None, fault_file=fault_file).deploy("v2")
    compose = [c for c in fake.calls if c[0][:2] == ["docker", "compose"]][0]
    assert compose[1]["TESTAPP_FAULT"] == "batch"
    assert "batch" not in hist.read_text(encoding="utf-8") and "fault" not in rec


def test_bad_fault_file_rejected_before_any_command(hist):
    fault_file = hist.parent / "testapp_fault"
    fault_file.parent.mkdir(parents=True)
    fault_file.write_text("oom; rm -rf /", encoding="utf-8")
    fake = FakeDocker(running="v1")
    with pytest.raises(DeployError):
        Deployer(fake, hist, sleep=lambda s: None, fault_file=fault_file).deploy("v2")
    assert fake.calls == []


def test_rollback_with_fresh_history_goes_to_baseline_v1(hist):
    fake = FakeDocker(running="v2")
    rec = Deployer(fake, hist, sleep=lambda s: None).rollback()
    assert rec["action"] == "rollback" and rec["from"] == "v2" and rec["to"] == "v1"


class LabelDocker(FakeDocker):
    def __init__(self, labels):
        super().__init__(running="v1")
        self.labels = labels

    def __call__(self, cmd, extra_env):
        if cmd[:3] == ["docker", "image", "inspect"] and "--format" in cmd and "Labels" in cmd[4]:
            v = cmd[-1].split(":")[1]
            if v not in self.labels:
                return subprocess.CompletedProcess(cmd, 1, "", "no such image")
            return subprocess.CompletedProcess(cmd, 0, self.labels[v] + "\n", "")
        return super().__call__(cmd, extra_env)


def fake_git(dirty="", changed=(), unknown=()):
    def git(args):
        if args[0] == "status":
            return subprocess.CompletedProcess(args, 0, dirty, "")
        commit = args[2]
        code = 128 if commit in unknown else 1 if commit in changed else 0
        return subprocess.CompletedProcess(args, code, "", "")
    return git


def test_image_freshness(hist):
    d = Deployer(LabelDocker({"v1": "aaa", "v2": "bbb", "v3": "aaa", "v4": "aaa", "latest": "aaa"}), hist, sleep=lambda s: None)  # testapp-test:latest -> key "latest"
    assert all(x["fresh"] for x in d.image_freshness(fake_git()).values())
    out = d.image_freshness(fake_git(changed=("bbb",)))
    assert out["v1"]["fresh"] and not out["v2"]["fresh"] and "changed" in out["v2"]["reason"]
    out = d.image_freshness(fake_git(unknown=("aaa",)))
    assert "unknown" in out["v1"]["reason"]
    out = d.image_freshness(fake_git(dirty=" M testapp/app.py"))
    assert not any(x["fresh"] for x in out.values())


def test_image_without_label_or_missing(hist):
    d = Deployer(LabelDocker({"v1": "<no value>"}), hist, sleep=lambda s: None)
    out = d.image_freshness(fake_git())
    assert out["v1"]["reason"] == "image has no commit label" and out["v2"]["reason"] == "image not built"
