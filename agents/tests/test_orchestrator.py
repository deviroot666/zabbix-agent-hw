"""Orchestrator flows with a fake test app / Zabbix and scripted agents (no API, no docker)."""
import asyncio
import subprocess
from datetime import datetime, timedelta

import pytest

import board_store
import orchestrator as orch
from common.runner import AgentResult
from deploy import Deployer


class FakeWorld:
    """Fake docker + Zabbix triggers driven by a fake clock."""

    def __init__(self, tmp):
        self.t = datetime(2026, 12, 15, 12, 0, tzinfo=orch.KST)
        self.running, self.v2_since, self.fault = "v1", None, None
        self.deployer = Deployer(self._docker, tmp / "history.jsonl", sleep=lambda s: None,
                                 fault_file=tmp / "fault")

    def _docker(self, cmd, extra_env):
        ok = lambda out="": subprocess.CompletedProcess(cmd, 0, out, "")
        if cmd[:2] == ["docker", "inspect"]:
            return ok(f"testapp:{self.running} running\n")
        if cmd[:3] == ["docker", "image", "inspect"]:
            return ok("sha256:x")
        if cmd[:2] == ["docker", "compose"]:
            self.running = extra_env["TESTAPP_VERSION"]
            self.v2_since = self.t if self.running == "v2" else None
            return ok()
        if cmd[:2] == ["docker", "exec"]:
            return ok("200\n")
        raise AssertionError(cmd)

    # Infra protocol
    stale = None

    def check_images(self):
        if self.stale:
            raise orch.StaleImages(self.stale)

    def write_fault(self, fault):
        self.fault = fault

    async def triggers(self):
        bad = self.running == "v2" and self.fault in ("config", "batch") and \
            (self.t - self.v2_since).total_seconds() >= 90
        health = 1 if bad and self.fault == "config" else 0
        return {"testapp health check failing": (health, 0), "testapp not responding": (0, 0),
                "testapp error log surge": (1 if bad else 0, 0), orch.RESTART_TRIGGER: (0, 0)}

    async def sleep(self, s):
        self.t += timedelta(seconds=s)

    def now(self):
        return self.t


class Recording(orch.ScriptedAgents):
    """Scripted agents that also record each task; the chief writes a chosen verdict."""

    def __init__(self, infra, run_id, chief_criteria=None, fail_role=None):
        super().__init__(infra, run_id)
        self.tasks, self.chief_criteria, self.fail_role = [], chief_criteria or {}, fail_role

    async def run(self, role, task, action):
        self.tasks.append((role, action, task))
        if role == self.fail_role:
            return AgentResult(role, "budget: scenario API call limit reached (26/26)")
        if role == "chief" and self.chief_criteria:
            c = {k: {"verdict": "PASS", "reason": "ok"} for k in board_store.CRITERIA}
            c.update({k: {"verdict": v, "reason": "test"} for k, v in self.chief_criteria.items()})
            worst = "FAIL" if "FAIL" in self.chief_criteria.values() else "PASS"
            self._board("chief").write_verdict(worst, c, "test")
            return AgentResult(role, "done")
        return await super().run(role, task, action)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(board_store, "BOARD_DIR", tmp_path / "board")
    return FakeWorld(tmp_path)


def go(name, world, **kw):
    run_id = f"t-{name}"
    agents = Recording(world, run_id, **kw)
    o = orch.Orchestrator(orch.SCENARIOS[name], run_id, world, agents, poll_s=15, quiet_s=0, log=lambda *a: None)
    rep = asyncio.run(o.run())
    events = o.board.read_all()
    return rep, events, agents


def kinds(events):
    return [(e["author"], e["kind"], e.get("result")) for e in events]


@pytest.mark.parametrize("name", ["config", "batch"])
def test_fault_scenario_rolls_back(world, name):
    rep, events, agents = go(name, world)
    assert world.fault == name
    assert kinds(events) == [
        ("deploy", "배포", "started"), ("zabbix", "관찰", "FAIL"), ("dev", "진단", None),
        ("orchestrator", "결정", None), ("deploy", "배포", "rolled_back"), ("zabbix", "관찰", "PASS"),
        ("chief", "평가", "PASS")]
    assert rep.rolled_back and rep.final_version == "v1"
    assert all(ok for _, ok, _ in rep.checks), rep.checks
    # observation ended early on the problem (90 s), not after the full 180 s
    assert dict(rep.waits)["observation window"] == 90


def test_normal_scenario_completes_without_rollback(world):
    rep, events, agents = go("normal", world)
    assert world.fault == "none"
    assert kinds(events) == [
        ("deploy", "배포", "started"), ("zabbix", "관찰", "PASS"), ("orchestrator", "결정", None),
        ("deploy", "배포", "completed"), ("chief", "평가", "PASS")]
    assert not rep.rolled_back and rep.final_version == "v2"
    assert dict(rep.waits)["observation window"] == 180
    assert all(ok for _, ok, _ in rep.checks), rep.checks


def test_truth_goes_only_to_the_chief_and_speed_excludes_waits(world):
    rep, events, agents = go("config", world)
    for role, action, task in agents.tasks:
        assert (orch.TRUTH_CONFIG in task) == (role == "chief")
    chief_task = agents.tasks[-1][2]
    assert "대기 시간은" in chief_task and "observation window" not in chief_task
    assert orch.TRUTH_CONFIG not in str(events)
    assert all(step != "observation window" for step, *_ in rep.timings)


def test_wrong_diagnosis_uses_scripted_dev_and_checks_chief(world):
    rep, events, agents = go("wrong-diagnosis", world, chief_criteria={"accuracy": "FAIL", "consistency": "FAIL"})
    assert "dev" not in [r for r, _, _ in agents.tasks]          # the real dev agent was never asked
    diag = [e for e in events if e["kind"] == "진단"][0]
    assert diag["author"] == "dev" and "자원" in diag["content"]
    assert dict((n, ok) for n, ok, _ in rep.checks)["평가 검증: 정확성 FAIL"]


def test_wrong_diagnosis_check_fails_when_chief_misses_it(world):
    rep, *_ = go("wrong-diagnosis", world)  # scripted chief says PASS everywhere
    assert not dict((n, ok) for n, ok, _ in rep.checks)["평가 검증: 정확성 FAIL"]


def test_budget_exhaustion_aborts_restores_v1_and_still_evaluates(world):
    rep, events, agents = go("config", world, fail_role="zabbix")
    assert rep.aborted.startswith("budget") and rep.final_version == "v1"
    decisions = [e["content"] for e in events if e["kind"] == "결정"]
    assert any("중단" in d for d in decisions) and any("v1로 직접 복구" in d for d in decisions)
    assert agents.tasks[-1][0] == "chief" and events[-1]["kind"] == "평가"


def test_stale_images_stop_before_anything_happens(world):
    world.stale = "testapp:v2 image sources changed since the image's commit"
    agents = Recording(world, "t-stale")
    o = orch.Orchestrator(orch.SCENARIOS["config"], "t-stale", world, agents, quiet_s=0, log=lambda *a: None)
    with pytest.raises(orch.StaleImages):
        asyncio.run(o.run())
    assert agents.tasks == [] and world.fault is None and world.running == "v1"
    assert o.board.read_all() == []
