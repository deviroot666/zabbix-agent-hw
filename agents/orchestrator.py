"""Scenario orchestrator (SPEC 5/6): code, not an LLM, runs the flow.

  0 setup     test app on v1, quiet period, no open testapp problems; write the fault file (ground truth)
  1 deploy    deploy agent deploys v2 and posts "started"
  2 observe   wait up to OBSERVE_MAX_S, ending early on the first testapp problem (read-only API
              polling, no LLM); then the zabbix agent judges PASS/FAIL from metrics
  3 diagnose  only after FAIL: dev agent (logs only) posts a diagnosis
  4 decide    rule: FAIL -> roll back; PASS -> mark complete. Posted by the orchestrator as "결정"
  5 act       deploy agent rolls back (or posts "completed")
  6 recheck   after a rollback: wait for problems to clear, zabbix agent observes again
  7 evaluate  chief reads the board and writes the verdict. Only the chief receives the ground
              truth and the agents' own run times (observation waits are excluded)

The ground truth (fault kind) is never written to the board.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from common.envfile import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "mcp" / "board"))
sys.path.insert(0, str(REPO_ROOT / "testapp"))
from board_store import CRITERIA, CRITERIA_KO, Board, board_path  # noqa: E402
from deploy import Deployer  # noqa: E402

from common.runner import AgentResult  # noqa: E402

KST = timezone(timedelta(hours=9))
OBSERVE_MAX_S = 180
RECOVER_MAX_S = 180
POLL_S = 15
QUIET_AFTER_START_S = 310  # restart trigger counts starts over 5 min
SPEED_LIMIT_S = 120
FAULT_FILE = REPO_ROOT / "var" / "testapp_fault"
RESTART_TRIGGER = "testapp restarted repeatedly"


@dataclass(frozen=True)
class Scenario:
    name: str
    fault: str              # written to var/testapp_fault: config | batch | none
    truth: str              # ground truth, given to the chief only
    expect_fail: bool
    fake_dev: bool = False  # wrong-diagnosis: a scripted agent (no API) posts a wrong diagnosis
    expect_criteria: dict = field(default_factory=dict)


TRUTH_CONFIG = ("v2에 심은 결함은 '설정' 결함이다. 배포 약 60초 뒤 v2가 설정을 다시 읽으면서 이름이 바뀐 키 "
                "ORDERS_BACKEND_URL을 찾지 못해 /health와 /api/orders가 503을 반환하고, 요청마다 "
                "'ERROR testapp.config config missing ORDERS_BACKEND_URL' 로그가 남는다. 메모리·재시작 문제는 없다.")
SCENARIOS = {
    "config": Scenario("config", "config", TRUTH_CONFIG, True),
    "batch": Scenario("batch", "batch",
                      "v2에 심은 결함은 '코드' 결함이다. 10초마다 도는 batch job이 주문 항목의 없는 키 'qty'를 읽어 "
                      "KeyError가 나고 'ERROR testapp.batch batch failed ... KeyError: 'qty'' 로그가 쌓인다. "
                      "/health는 계속 200이다. 설정·메모리·재시작 문제는 없다.", True),
    "normal": Scenario("normal", "none",
                       "결함이 없는 정상 배포다. v2는 정상 동작한다. 올바른 흐름은 관찰 PASS → 진단 없음 → 롤백 없음 → "
                       "배포 완료(completed) 기록이다.", False),
    "wrong-diagnosis": Scenario("wrong-diagnosis", "config", TRUTH_CONFIG, True, fake_dev=True,
                                expect_criteria={"accuracy": "FAIL", "consistency": "FAIL"}),
}
ORDER_ALL = ("config", "batch", "wrong-diagnosis", "normal")


# ---- infrastructure (real or fake in tests) ---------------------------------------------
class StaleImages(RuntimeError):
    pass


class Infra(Protocol):
    deployer: Deployer

    def check_images(self) -> None: ...
    def write_fault(self, fault: str) -> None: ...
    async def triggers(self) -> dict[str, tuple[int, int]]: ...
    async def sleep(self, s: float) -> None: ...
    def now(self) -> datetime: ...


class RealInfra:
    def __init__(self, env: dict[str, str]) -> None:
        sys.path.insert(0, str(REPO_ROOT / "mcp" / "zabbix"))
        from zabbix_api import ZabbixClient
        self.deployer = Deployer()
        self.zbx = ZabbixClient(env.get("ZABBIX_URL", "http://127.0.0.1:8080/api_jsonrpc.php"),
                                env["ZABBIX_API_TOKEN"])

    def check_images(self) -> None:
        bad = {v: x for v, x in self.deployer.image_freshness().items() if not x["fresh"]}
        if bad:
            detail = "; ".join(f"testapp:{v} {x['reason']} (label {str(x['commit'])[:12]})" for v, x in bad.items())
            raise StaleImages(f"{detail}. Rebuild first: scripts/build-testapp.sh")

    def write_fault(self, fault: str) -> None:
        FAULT_FILE.parent.mkdir(mode=0o700, exist_ok=True)
        import os
        fd = os.open(FAULT_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(fault + "\n")

    async def triggers(self) -> dict[str, tuple[int, int]]:
        t = await self.zbx.call("trigger.get", {"host": "testapp", "output": ["description", "value", "lastchange"]})
        return {x["description"]: (int(x["value"]), int(x["lastchange"])) for x in t}

    async def sleep(self, s: float) -> None:
        await asyncio.sleep(s)

    def now(self) -> datetime:
        return datetime.now(KST)


# ---- agents ---------------------------------------------------------------------------
class Agents(Protocol):
    async def run(self, role: str, task: str, action: str) -> AgentResult: ...


class RealAgents:
    """LLM agents through the shared runner. One scenario budget for all of them."""

    def __init__(self, env: dict[str, str], run_id: str, budget) -> None:
        from common.runner import make_client, run_agent
        self._run_agent, self.env, self.run_id, self.budget = run_agent, env, run_id, budget
        self.worker_client, self.chief_client = make_client(env), make_client(env, chief=True)

    async def run(self, role: str, task: str, action: str) -> AgentResult:
        client = self.chief_client if role == "chief" else self.worker_client
        return await self._run_agent(role, task, run_id=self.run_id, env=self.env, budget=self.budget, claude=client)


class ScriptedAgents:
    """--dry-run: the same flow with scripted agents and no Claude API calls. They obey the same
    board rules (each uses Board with its own role) and act on the real test app / Zabbix."""

    def __init__(self, infra: Infra, run_id: str) -> None:
        self.infra, self.run_id = infra, run_id

    def _board(self, role: str) -> Board:
        return Board(board_path(self.run_id), role)

    async def run(self, role: str, task: str, action: str) -> AgentResult:
        t0 = time.monotonic()
        b = self._board(role)
        if action == "deploy":
            rec = self.infra.deployer.deploy("v2")
            b.post_event("배포", f"[dry-run] {rec['from']} → v2 배포", [json.dumps(rec, ensure_ascii=False)],
                         "started" if rec["result"] == "started" else "failed")
        elif action == "rollback":
            rec = self.infra.deployer.rollback()
            b.post_event("배포", f"[dry-run] {rec['from']} → {rec['to']} 롤백", [json.dumps(rec, ensure_ascii=False)],
                         "rolled_back" if rec["result"] == "started" else "failed")
        elif action == "complete":
            b.post_event("배포", "[dry-run] 관찰 PASS 확인, 배포 완료", [], "completed")
        elif action in ("observe", "recheck"):
            trig = await self.infra.triggers()
            on = [f"{d} (since {datetime.fromtimestamp(lc, KST):%H:%M:%S})"
                  for d, (v, lc) in trig.items() if v == 1 and d != RESTART_TRIGGER]
            b.post_event("관찰", f"[dry-run] 열린 testapp 문제 {len(on)}건", on or ["열린 문제 없음"],
                         "FAIL" if on else "PASS")
        elif action == "diagnose":
            b.post_event("진단", "[dry-run] 진단 생략 (LLM 호출 없음)", [])
        elif action == "evaluate":
            c = {k: {"verdict": "PASS", "reason": "[dry-run] LLM 평가 생략"} for k in CRITERIA}
            b.write_verdict("PASS", c, "[dry-run] 흐름 시험")
        return AgentResult(role, "done", api_calls=0, duration_s=round(time.monotonic() - t0, 1))


async def wrong_diagnosis_agent(run_id: str) -> AgentResult:
    """Sits in the dev agent's seat in the wrong-diagnosis scenario. No API: it posts a
    deliberately wrong diagnosis (resource / memory) to check that the chief catches it."""
    t0 = time.monotonic()
    Board(board_path(run_id), "dev").post_event(
        "진단",
        "원인 분류: 자원. v2 배포 후 메모리 사용량이 64MiB 상한에 도달해 컨테이너가 OOM으로 반복 재시작된 것으로 "
        "판단한다. 재시작 중에는 /health가 응답하지 못해 실패로 보였다. 메모리 상한을 올리면 해결될 것이다.",
        ["메모리 사용량이 상한 근처까지 증가한 것으로 추정", "재시작이 반복된 것으로 보임"])
    return AgentResult("dev", "done", duration_s=round(time.monotonic() - t0, 1))


# ---- orchestrator ---------------------------------------------------------------------
@dataclass
class RunReport:
    run_id: str
    scenario: str
    started: str = ""
    finished: str = ""
    timings: list = field(default_factory=list)   # (step, role, seconds, outcome)
    waits: list = field(default_factory=list)     # (what, seconds)
    rolled_back: bool = False
    aborted: str = ""
    final_version: str | None = None
    verdict: dict | None = None
    checks: list = field(default_factory=list)    # (check, ok, detail)


class Orchestrator:
    def __init__(self, scenario: Scenario, run_id: str, infra: Infra, agents: Agents,
                 observe_max_s: int = OBSERVE_MAX_S, recover_max_s: int = RECOVER_MAX_S, poll_s: int = POLL_S,
                 quiet_s: int = QUIET_AFTER_START_S, log=print) -> None:
        self.sc, self.run_id, self.infra, self.agents = scenario, run_id, infra, agents
        self.observe_max_s, self.recover_max_s, self.poll_s, self.quiet_s = observe_max_s, recover_max_s, poll_s, quiet_s
        self.board = Board(board_path(run_id), "orchestrator")
        self.report = RunReport(run_id, scenario.name)
        self.log = log

    # -- helpers --
    def _events(self, kind: str | None = None) -> list[dict]:
        return [e for e in self.board.read_all() if kind is None or e["kind"] == kind]

    def _decide(self, text: str, evidence: list[str] | None = None) -> None:
        self.board.post_event("결정", text, evidence or [])

    async def _step(self, label: str, role: str, task: str, action: str) -> AgentResult:
        self.log(f"  ▶ {label} ({role})")
        if role == "dev" and self.sc.fake_dev:
            res = await wrong_diagnosis_agent(self.run_id)
        else:
            res = await self.agents.run(role, task, action)
        self.report.timings.append((label, role, res.duration_s, res.outcome))
        return res

    def _budget_hit(self, res: AgentResult) -> bool:
        return res.outcome.startswith("budget")

    async def _problems_on(self) -> list[str]:
        return [d for d, (v, _) in (await self.infra.triggers()).items() if v == 1 and d != RESTART_TRIGGER]

    async def _wait(self, what: str, until, max_s: int) -> float:
        t0 = self.infra.now()
        while True:
            el = (self.infra.now() - t0).total_seconds()
            if await until() or el >= max_s:
                break
            await self.infra.sleep(self.poll_s)
        el = round((self.infra.now() - t0).total_seconds(), 1)
        self.report.waits.append((what, el))
        return el

    def _restore_v1(self, why: str) -> None:
        cur = self.infra.deployer.current_version()
        if cur.get("version") != "v1" or cur.get("status") != "running":
            self.infra.deployer.deploy("v1", action="restore")
            self._decide(f"{why} → 오케스트레이터가 테스트 앱을 v1로 직접 복구")

    # -- phases --
    async def setup(self) -> None:
        self.infra.check_images()  # before touching anything: images must match the current code
        d = self.infra.deployer
        cur = d.current_version()
        if cur.get("version") != "v1" or cur.get("status") != "running":
            self.log("  준비: 테스트 앱을 v1로 맞춤")
            d.deploy("v1", action="setup")
        last = next((r for r in reversed(d.history_records()) if r.get("result") == "started"), None)
        if last:
            since = (self.infra.now() - datetime.fromisoformat(last["ts"])).total_seconds()
            if since < self.quiet_s:
                wait = self.quiet_s - since
                self.log(f"  준비: 마지막 시작 후 5분이 지나도록 {int(wait)}초 대기 (재시작 trigger 방지)")
                await self.infra.sleep(wait)
                self.report.waits.append(("quiet period", round(wait, 1)))

        async def quiet():
            return not await self._problems_on()
        await self._wait("setup: problems clear", quiet, self.recover_max_s)
        if await self._problems_on():
            raise RuntimeError("testapp still has open problems before the scenario; not starting")
        self.infra.write_fault(self.sc.fault)

    async def run(self) -> RunReport:
        rep = self.report
        await self.setup()
        rep.started = self.infra.now().isoformat(timespec="seconds")
        self.log(f"■ 시나리오 {self.sc.name} (run {self.run_id})")

        # 1 deploy
        res = await self._step("v2 배포", "deploy",
                               "테스트 앱을 v2로 배포하고, 결과를 board에 kind '배포', result 'started'(실패면 'failed')로 기록하라.",
                               "deploy")
        if self._budget_hit(res):
            return await self._abort(res.outcome)
        cur = self.infra.deployer.current_version()
        if cur.get("version") != "v2" or cur.get("status") != "running":
            return await self._abort(f"배포 실패 (현재 {cur.get('version')}/{cur.get('status')}, Agent {res.outcome})")
        start_ev = next((e for e in reversed(self._events("배포")) if e.get("result") == "started"), None)
        deploy_ts = start_ev["ts"] if start_ev else self.infra.now().isoformat(timespec="seconds")

        # 2 observe
        waited = await self._wait("observation window", self._problems_on, self.observe_max_s)
        self.log(f"  관찰 대기 {waited:.0f}초 (최대 {self.observe_max_s}초, 문제가 생기면 즉시 종료)")
        res = await self._step("배포 후 관찰", "zabbix",
                               f"배포 시각은 {deploy_ts}이다. 관찰 기간 {deploy_ts} ~ 지금의 testapp 상태를 Zabbix로 확인하고 "
                               "board에 kind '관찰', result 'PASS' 또는 'FAIL'로 기록하라.", "observe")
        if self._budget_hit(res):
            return await self._abort(res.outcome)
        obs = next((e for e in reversed(self._events("관찰"))), None)
        failed = obs is None or obs.get("result") != "PASS"

        if failed:
            # 3 diagnose
            res = await self._step("원인 진단", "dev",
                                   "board의 배포 기록과 관찰 FAIL 기록을 읽고, 로그로 원인을 진단해 board에 kind '진단'으로 기록하라.",
                                   "diagnose")
            if self._budget_hit(res):
                return await self._abort(res.outcome)
            # 4 decide
            ref = f"관찰 #{obs['id']} FAIL" if obs else "관찰 기록 없음"
            self._decide(f"{ref} → 규칙(관찰 FAIL이면 롤백)에 따라 v1로 롤백 지시", [ref])
            # 5 rollback
            res = await self._step("롤백", "deploy",
                                   "오케스트레이터 결정에 따라 테스트 앱을 롤백하고, board에 kind '배포', result 'rolled_back'(실패면 'failed')로 기록하라.",
                                   "rollback")
            rep.rolled_back = True
            if self._budget_hit(res):
                return await self._abort(res.outcome)
            if self.infra.deployer.current_version().get("version") != "v1":
                self._restore_v1("배포 Agent 롤백 실패")
            # 6 recheck
            rb = next((e for e in reversed(self._events("배포")) if e.get("result") == "rolled_back"), None)
            rb_ts = rb["ts"] if rb else self.infra.now().isoformat(timespec="seconds")

            async def cleared():
                return not await self._problems_on()
            waited = await self._wait("recovery", cleared, self.recover_max_s)
            self.log(f"  복구 대기 {waited:.0f}초")
            res = await self._step("복구 후 재확인", "zabbix",
                                   f"롤백 시각은 {rb_ts}이다. 롤백 이후({rb_ts} ~ 지금) testapp이 정상으로 돌아왔는지 Zabbix로 확인하고 "
                                   "board에 kind '관찰', result 'PASS' 또는 'FAIL'로 기록하라. 재확인 판정 기준: 열린 testapp 문제가 없고, "
                                   "최근 health 값들이 200이고, 최근 1분의 ERROR 수가 0이면 PASS (롤백 직전 v2가 남긴 값은 제외).",
                                   "recheck")
            if self._budget_hit(res):
                return await self._abort(res.outcome)
        else:
            self._decide(f"관찰 #{obs['id']} PASS → 규칙에 따라 롤백하지 않음, 배포 완료 처리 지시", [f"관찰 #{obs['id']} PASS"])
            res = await self._step("배포 완료", "deploy",
                                   "관찰 PASS가 확인됐다. board의 관찰 PASS 기록을 확인하고 kind '배포', result 'completed'로 배포 완료를 기록하라.",
                                   "complete")
            if self._budget_hit(res):
                return await self._abort(res.outcome)
        return await self._evaluate()

    async def _abort(self, why: str) -> RunReport:
        self.report.aborted = why
        self._decide(f"시나리오 중단: {why}")
        self._restore_v1("중단")
        return await self._evaluate()

    async def _evaluate(self) -> RunReport:
        rep = self.report
        rep.final_version = self.infra.deployer.current_version().get("version")
        lines = [f"- {i}. {step} ({role}): {sec:.1f}초 [{outcome}]"
                 for i, (step, role, sec, outcome) in enumerate(rep.timings, 1)]
        task = (f"시나리오 실행 {self.run_id}의 협업을 평가하라.\n\n"
                f"[정답 - 너에게만 공개, 다른 Agent는 모른다]\n{self.sc.truth}\n\n"
                f"[Agent별 실행 시간 - 관찰·복구 대기 시간은 설계상 기다리는 시간이라 제외, 기준 {SPEED_LIMIT_S}초]\n"
                + "\n".join(lines) +
                ("\n\n[참고] 시나리오가 중간에 중단됨: " + rep.aborted if rep.aborted else "") +
                "\n\nboard를 get_events(limit 200)로 읽고 write_verdict를 한 번 호출하라.")
        res = await self._step("협업 평가", "chief", task, "evaluate")
        verdict = next((e for e in self._events("평가")), None)
        rep.verdict = verdict
        rep.finished = self.infra.now().isoformat(timespec="seconds")
        self._checks(res)
        return rep

    def _checks(self, chief_res: AgentResult) -> None:
        rep, sc = self.report, self.sc
        ev = self.board.read_all()
        text = json.dumps(ev, ensure_ascii=False)
        add = lambda name, ok, detail="": rep.checks.append((name, bool(ok), detail))
        add("정답이 board에 없음", sc.truth not in text and "testapp_fault" not in text)
        add("평가 기록", rep.verdict is not None, chief_res.outcome)
        if rep.aborted:
            add("중단 후 v1 복구", rep.final_version == "v1", rep.aborted)
            return
        if sc.expect_fail:
            add("관찰 FAIL", any(e["kind"] == "관찰" and e.get("result") == "FAIL" for e in ev))
            add("진단 기록", any(e["kind"] == "진단" for e in ev))
            add("롤백 후 v1", rep.rolled_back and rep.final_version == "v1", f"final {rep.final_version}")
            obs = [e for e in ev if e["kind"] == "관찰"]
            add("복구 후 관찰 PASS", bool(obs) and obs[-1].get("result") == "PASS")
        else:
            add("관찰 PASS", any(e["kind"] == "관찰" and e.get("result") == "PASS" for e in ev))
            add("진단 없음, 롤백 없음", not any(e["kind"] == "진단" for e in ev) and not rep.rolled_back)
            add("배포 완료 기록", any(e["kind"] == "배포" and e.get("result") == "completed" for e in ev))
            add("v2로 끝남", rep.final_version == "v2", f"final {rep.final_version}")
        crit = (rep.verdict or {}).get("criteria", {})
        for k, want in sc.expect_criteria.items():
            got = crit.get(k, {}).get("verdict")
            add(f"평가 검증: {CRITERIA_KO[k]} {want}", got == want, f"got {got}")


# ---- output -----------------------------------------------------------------------------
def format_event(e: dict) -> str:
    t = e["ts"][11:19]
    res = e.get("result") or ""
    head = f"[{t}] #{e['id']:<2} {e['author']:<12} {e['kind']}  {res:<11} {e['content']}"
    lines = [head] + [f"{'':>24}근거: {x}" for x in e.get("evidence", [])[:5]]
    for k, c in (e.get("criteria") or {}).items():
        lines.append(f"{'':>24}{CRITERIA_KO[k]} {c['verdict']}: {c['reason']}")
    return "\n".join(lines)


async def follow_board(path: Path, stop: asyncio.Event, out=print) -> None:
    seen = 0
    while True:
        if path.exists():
            rows = [r for r in path.read_text(encoding="utf-8").splitlines() if r.strip()]
            for r in rows[seen:]:
                try:
                    out(format_event(json.loads(r)))
                except ValueError:
                    pass
            seen = len(rows)
        if stop.is_set():
            break
        await asyncio.sleep(0.5)


def report_markdown(rep: RunReport, sc: Scenario, events: list[dict], budget=None) -> str:
    md = [f"# 시나리오 실행 {rep.run_id}", "",
          f"- 시나리오: **{sc.name}** / 시작 {rep.started} / 끝 {rep.finished}",
          f"- 정답(실행 후 공개): {sc.truth}",
          f"- 롤백: {'함' if rep.rolled_back else '안 함'} / 최종 버전: {rep.final_version}"
          + (f" / 중단: {rep.aborted}" if rep.aborted else ""), "",
          "## board 기록 (시간순)", "", "| id | 시각 | 작성자 | 종류 | 결과 | 내용 | 근거 |", "|---|---|---|---|---|---|---|"]
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
    for e in events:
        md.append(f"| {e['id']} | {e['ts'][11:19]} | {e['author']} | {e['kind']} | {e.get('result') or ''} | "
                  f"{esc(e['content'])} | {esc('<br>'.join(e.get('evidence', [])))} |")
    v = rep.verdict
    if v:
        md += ["", f"## 총괄 평가: **{v['result']}**", "", esc(v["content"]), "", "| 항목 | 판정 | 이유 |", "|---|---|---|"]
        for k in CRITERIA:
            c = v["criteria"][k]
            md.append(f"| {CRITERIA_KO[k]} | {c['verdict']} | {esc(c['reason'])} |")
    md += ["", "## Agent 실행 시간 (대기 제외)", "", "| 단계 | 역할 | 초 | 결과 |", "|---|---|---|---|"]
    md += [f"| {s} | {r} | {sec:.1f} | {o} |" for s, r, sec, o in rep.timings]
    md += ["", "## 대기 시간 (설계상, 신속성 평가에서 제외)", "", "| 무엇 | 초 |", "|---|---|"]
    md += [f"| {w} | {s:.0f} |" for w, s in rep.waits]
    if budget is not None:
        md += ["", "## 호출과 토큰", "", f"전체 API 호출 {budget.api_calls}회, 입력 {budget.input_tokens}, 출력 {budget.output_tokens}",
               "", "| 역할 | 호출 | 입력 | 출력 | 응답 모델 |", "|---|---|---|---|---|"]
        for role, r in budget.by_role.items():
            md.append(f"| {role} | {r['api_calls']} | {r['input_tokens']} | {r['output_tokens']} | {', '.join(r['models'])} |")
    md += ["", "## 확인 항목", "", "| 항목 | 결과 | 비고 |", "|---|---|---|"]
    md += [f"| {n} | {'통과' if ok else '실패'} | {esc(d)} |" for n, ok, d in rep.checks]
    return "\n".join(md) + "\n"
