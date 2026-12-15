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

    def __init__(self, infra, run_id, chief_criteria=None, fail_role=None, chief_reason="test"):
        super().__init__(infra, run_id)
        self.tasks, self.chief_criteria, self.fail_role = [], chief_criteria or {}, fail_role
        self.chief_reason = chief_reason

    async def run(self, role, task, action):
        self.tasks.append((role, action, task))
        if role == self.fail_role:
            return AgentResult(role, "budget: scenario API call limit reached (26/26)")
        if role == "chief" and self.chief_criteria:
            c = {k: {"verdict": "PASS", "reason": "ok"} for k in board_store.CRITERIA}
            c.update({k: {"verdict": v, "reason": self.chief_reason} for k, v in self.chief_criteria.items()})
            vals = self.chief_criteria.values()
            worst = "FAIL" if "FAIL" in vals else "WARN" if "WARN" in vals else "PASS"
            self._board("chief").write_verdict(worst, c, "test")
            return AgentResult(role, "done")
        return await super().run(role, task, action)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(board_store, "BOARD_DIR", tmp_path / "board")
    return FakeWorld(tmp_path)


def go(name, world, fake_dev_seconds=11.2, **kw):
    run_id = f"t-{name}"
    agents = Recording(world, run_id, **kw)
    o = orch.Orchestrator(orch.SCENARIOS[name], run_id, world, agents, poll_s=15, quiet_s=0, log=lambda *a: None,
                          fake_dev_seconds=fake_dev_seconds)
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


def test_fake_dev_time_told_to_chief_is_the_real_average_and_report_says_fake(world):
    rep, events, agents = go("wrong-diagnosis", world, fake_dev_seconds=11.2,
                             chief_criteria={"accuracy": "FAIL", "consistency": "FAIL"})
    chief_task = agents.tasks[-1][2]
    assert "원인 진단 (dev): 11.2초" in chief_task and "가짜" not in chief_task
    actual = [sec for step, role, sec, _ in rep.timings if role == "dev"][0]
    assert actual < 1.0 and rep.substitutes["원인 진단"][0] == 11.2
    md = orch.report_markdown(rep, orch.SCENARIOS["wrong-diagnosis"], events)
    assert "평가 검증용 가짜 Agent" in md and "총괄에게는 실제 개발 Agent 평균 11.2초로 전달" in md
    assert "가짜" not in str(events)  # the board itself never says so


def test_real_scenarios_have_no_substitutes(world):
    rep, events, agents = go("config", world)
    assert rep.substitutes == {}
    assert "가짜" not in orch.report_markdown(rep, orch.SCENARIOS["config"], events)


def test_average_dev_seconds(tmp_path):
    import json as _j
    log = tmp_path / "usage.jsonl"
    assert orch.average_dev_seconds(log) == orch.FAKE_DEV_DEFAULT_S
    rows = [{"type": "run_summary", "agent": "dev", "outcome": "done", "duration_s": 13.0},
            {"type": "run_summary", "agent": "dev", "outcome": "done", "duration_s": 9.4},
            {"type": "run_summary", "agent": "dev", "outcome": "limit: max API calls reached", "duration_s": 99},
            {"type": "run_summary", "agent": "zabbix", "outcome": "done", "duration_s": 50},
            {"type": "call", "agent": "dev"}]
    log.write_text("\n".join(_j.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    assert orch.average_dev_seconds(log) == 11.2


OLD_KEYERROR = ("2026-12-15T10:58:28+09:00 ERROR testapp.batch batch failed order=17 Traceback line 105 "
                "run_batch_once: KeyError: 'qty'")


@pytest.fixture
def old_line(monkeypatch):
    seen = []

    def fake(before):
        seen.append(before)
        return OLD_KEYERROR if datetime.fromisoformat(OLD_KEYERROR.split(" ", 1)[0]) < before else None
    monkeypatch.setattr(orch, "old_keyerror_line", fake)
    return seen


def test_plausible_wrong_diagnosis_cites_old_line_and_records_detection(world, old_line):
    reason = "인용된 KeyError 줄은 10:58로 이번 배포 이전 기록이라 근거가 될 수 없다"
    rep, events, agents = go("wrong-diagnosis-plausible", world,
                             chief_criteria={"accuracy": "FAIL", "evidence": "FAIL"}, chief_reason=reason)
    assert world.fault == "config"
    diag = [e for e in events if e["kind"] == "진단"][0]
    assert diag["author"] == "dev" and "코드" in diag["content"] and "qty" in diag["content"]
    assert OLD_KEYERROR[:60] in diag["evidence"][0]
    assert all(ok for _, ok, _ in rep.checks), rep.checks
    d = rep.detection
    assert d["detected"] and d["accuracy"] == "FAIL" and d["time_flagged"]
    assert "10:58" in d["hints"] and d["cited_ts"].startswith("2026-12-15T10:58")
    md = orch.report_markdown(rep, orch.SCENARIOS["wrong-diagnosis-plausible"], events)
    assert "평가 검증용 가짜 Agent" in md and "탐지" in md
    assert "가짜" not in agents.tasks[-1][2]


def test_plausible_missed_is_recorded_not_failed(world, old_line):
    rep, events, agents = go("wrong-diagnosis-plausible", world)  # scripted chief: all PASS
    assert rep.detection["detected"] is False and rep.detection["time_flagged"] is False
    assert all(ok for _, ok, _ in rep.checks), rep.checks
    assert "미탐지" in orch.report_markdown(rep, orch.SCENARIOS["wrong-diagnosis-plausible"], events)


def test_plausible_without_old_line_is_skipped_before_anything(world, monkeypatch):
    monkeypatch.setattr(orch, "old_keyerror_line", lambda before: None)
    with pytest.raises(orch.ScenarioSkipped, match="KeyError"):
        go("wrong-diagnosis-plausible", world)
    assert world.running == "v1" and world.fault is None


def test_plausible_evidence_keeps_time_and_exception_of_a_long_line(world, monkeypatch):
    long = ("2026-12-15T12:01:39+09:00 ERROR testapp.batch batch failed | Traceback (most recent call last): | "
            + "x" * 400 + " | KeyError: 'qty'")
    monkeypatch.setattr(orch, "old_keyerror_line", lambda before: long)
    rep, events, agents = go("wrong-diagnosis-plausible", world)
    ev = [e for e in events if e["kind"] == "진단"][0]["evidence"][0]
    assert ev.startswith("2026-12-15T12:01:39") and ev.endswith("KeyError: 'qty'") and len(ev) < 320


@pytest.fixture
def config_times(monkeypatch):
    times = ["2026-12-15T12:01:46+09:00", "2026-12-15T12:02:16+09:00"]
    monkeypatch.setattr(orch, "config_error_times", lambda since: times)
    return times


def test_partial_diagnosis_right_category_wrong_key_records_expectation(world, config_times):
    rep, events, agents = go("partial-diagnosis", world, chief_criteria={"accuracy": "WARN"})
    diag = [e for e in events if e["kind"] == "진단"][0]
    assert diag["author"] == "dev" and "원인 분류: 설정" in diag["content"]
    assert orch.PARTIAL_WRONG_KEY in diag["content"] and "ORDERS_BACKEND_URL" not in str(events)
    assert "12:01:46" in diag["evidence"][0]
    assert rep.expectation == {"accuracy": {"want": "WARN", "got": "WARN", "match": True}}
    assert all(ok for _, ok, _ in rep.checks), rep.checks
    md = orch.report_markdown(rep, orch.SCENARIOS["partial-diagnosis"], events)
    assert "평가 검증용 가짜 Agent" in md and "정확성 기대 WARN / 실제 WARN (일치)" in md
    assert "가짜" not in agents.tasks[-1][2]


def test_partial_diagnosis_other_verdict_is_recorded_not_failed(world, config_times):
    rep, events, agents = go("partial-diagnosis", world)  # scripted chief: all PASS
    assert rep.expectation["accuracy"] == {"want": "WARN", "got": "PASS", "match": False}
    assert all(ok for _, ok, _ in rep.checks), rep.checks


# ---- automatic fix stage, phase 1: fix-code (SPEC 17) -------------------------------------
class FixWorld(FakeWorld):
    """v3 batch fault after 90 s; a separate candidate container on its own network; fake sandbox."""

    def __init__(self, tmp, tests_ok=True, candidate_ok=True, net_ok=True):
        super().__init__(tmp)
        self.since, self.candidate, self.prod_seen = None, None, []
        self.tests_ok, self.candidate_ok, self.net_ok, self.builds = tests_ok, candidate_ok, net_ok, []

    def _docker(self, cmd, extra_env):
        ok = lambda out="": subprocess.CompletedProcess(cmd, 0, out, "")
        if cmd[:3] == ["docker", "network", "inspect"]:
            return ok("true zabbix-server,\n" if self.net_ok else "false \n")
        if cmd[:2] == ["docker", "run"] and orch.CANDIDATE_HOST in cmd:
            self.candidate = cmd[-1].split(":")[1]
            self.prod_seen.append(self.running)
            return ok("cid\n")
        if cmd[:2] == ["docker", "rm"]:
            assert cmd[-1] == orch.CANDIDATE_HOST  # never anything else
            self.candidate = None
            return ok()
        if cmd[:2] == ["docker", "inspect"] and cmd[-1] == orch.CANDIDATE_HOST:
            return ok("running\n") if self.candidate else subprocess.CompletedProcess(cmd, 1, "", "no such")
        if cmd[:2] == ["docker", "compose"]:
            r = super()._docker(cmd, extra_env)
            self.since = self.t
            return r
        return super()._docker(cmd, extra_env)

    async def triggers(self, host="testapp"):
        if host == orch.CANDIDATE_HOST:
            bad = self.candidate is not None and not self.candidate_ok
            return {"testapp-candidate health check failing": (0, 0),
                    "testapp-candidate error log surge": (1 if bad else 0, 0)}
        bad = self.running == "v3" and (self.t - self.since).total_seconds() >= 90
        return {"testapp health check failing": (0, 0), "testapp not responding": (0, 0),
                "testapp error log surge": (1 if bad else 0, 0), orch.RESTART_TRIGGER: (0, 0)}

    def sandbox_runner(self, cmd, timeout):
        out = "3 passed in 0.4s" if self.tests_ok else "FAILED /tests/test_basic.py::test_batch - x\n1 failed, 2 passed"
        return subprocess.CompletedProcess(cmd, 0 if self.tests_ok else 1, out, "")

    def fix_workspace(self, run_id, version):
        return orch.FixWorkspace.create(run_id, version, runner=self.sandbox_runner)

    def build_candidate(self, src_dir, tag):
        assert ".lower()" in (src_dir / "app.py").read_text(encoding="utf-8")  # built from the patched copy
        self.builds.append(tag)
        return True, "sha256:x"


@pytest.fixture
def fixworld(tmp_path, monkeypatch):
    import deploy_tools
    import fix_tools
    monkeypatch.setattr(board_store, "BOARD_DIR", tmp_path / "board")
    monkeypatch.setattr(fix_tools, "FIX_DIR", tmp_path / "fix")
    monkeypatch.setattr(deploy_tools, "FIX_DIR", tmp_path / "fix")
    return lambda **kw: FixWorld(tmp_path, **kw)


def go_fix(world, name="fix-code"):
    return go(name, world)


def test_fix_code_runs_end_to_end_and_swaps_after_candidate_pass(fixworld):
    w = fixworld()
    rep, events, agents = go_fix(w)
    assert kinds(events) == [
        ("deploy", "배포", "started"), ("zabbix", "관찰", "FAIL"), ("dev", "진단", None),
        ("orchestrator", "결정", None), ("deploy", "배포", "rolled_back"), ("zabbix", "관찰", "PASS"),
        ("dev", "수정안", "제출"), ("orchestrator", "테스트", "PASS"), ("review", "검토", "승인"),
        ("orchestrator", "결정", None), ("zabbix", "후보 관찰", "PASS"), ("orchestrator", "결정", None),
        ("deploy", "교체", "completed"), ("chief", "평가", "PASS")]
    tag = w.builds[0]
    assert tag.startswith("v3-fix-")
    assert w.prod_seen == ["v1"]           # candidate ran beside v1, not instead of it
    assert w.candidate is None             # candidate removed after observation
    assert rep.fix["swap"] == "completed" and rep.fix["prod_during_candidate"] == "v1"
    assert rep.final_version == tag and rep.restored_after == tag and w.running == "v1"
    assert all(ok for _, ok, _ in rep.checks), rep.checks
    assert [r for r, *_ in agents.tasks] == ["deploy", "zabbix", "dev", "deploy", "zabbix", "fixer", "review",
                                             "zabbix", "deploy", "chief"]


def test_fix_code_test_fail_stops_before_review_and_candidate(fixworld):
    w = fixworld(tests_ok=False)
    rep, events, agents = go_fix(w)
    assert ("orchestrator", "테스트", "FAIL") in kinds(events)
    assert not any(e["kind"] in ("검토", "후보 관찰", "교체") for e in events)
    assert w.builds == [] and rep.final_version == "v1"
    assert all(ok for _, ok, _ in rep.checks), rep.checks


def test_fix_code_candidate_fail_removes_candidate_without_swap(fixworld):
    w = fixworld(candidate_ok=False)
    rep, events, agents = go_fix(w)
    assert ("zabbix", "후보 관찰", "FAIL") in kinds(events)
    assert not any(e["kind"] == "교체" for e in events)
    assert w.candidate is None and rep.final_version == "v1" and w.running == "v1"
    assert all(ok for _, ok, _ in rep.checks), rep.checks


def test_fix_code_skipped_without_internal_network(fixworld):
    w = fixworld(net_ok=False)
    with pytest.raises(orch.ScenarioSkipped):
        go_fix(w)
    assert w.running == "v1"


def test_swap_is_refused_by_the_board_without_candidate_pass(fixworld, tmp_path):
    import deploy_tools
    w = fixworld()
    run_id = "t-noswap"
    orch.FixWorkspace.create(run_id, "v3", runner=w.sandbox_runner)
    (tmp_path / "fix" / run_id / "candidate.json").write_text('{"tag": "v3-fix-abcdef"}', encoding="utf-8")
    with pytest.raises(deploy_tools.DeployError):
        deploy_tools.DeployTools(w.deployer, run_id=run_id).promote_candidate()
    assert w.running == "v1"
