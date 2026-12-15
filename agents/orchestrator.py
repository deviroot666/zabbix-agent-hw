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
import hashlib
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
sys.path.append(str(REPO_ROOT / "mcp" / "fix"))
sys.path.append(str(REPO_ROOT / "mcp" / "deploy"))
from board_store import CRITERIA, CRITERIA_KO, Board, board_path  # noqa: E402
from deploy import Deployer  # noqa: E402
from fix_tools import FixWorkspace  # noqa: E402

from common.runner import AgentResult  # noqa: E402

KST = timezone(timedelta(hours=9))
OBSERVE_MAX_S = 180
RECOVER_MAX_S = 180
POLL_S = 15
QUIET_AFTER_START_S = 310  # restart trigger counts starts over 5 min
SPEED_LIMIT_S = 120
FAKE_DEV_DEFAULT_S = 12.0   # used when no real dev agent run has been logged yet
FAKE_DEV_NOTE = "평가 검증용 가짜 Agent (API 호출 없음, 일부러 틀린 진단)"
FAULT_FILE = REPO_ROOT / "var" / "testapp_fault"
RESTART_TRIGGER = "testapp restarted repeatedly"


@dataclass(frozen=True)
class Scenario:
    name: str
    fault: str              # written to var/testapp_fault: config | batch | none
    truth: str              # ground truth, given to the chief only
    expect_fail: bool
    fake_dev: str = ""      # "" real dev agent | "wrong" obviously wrong | "plausible" wrong but log-backed
    detection: bool = False  # record whether the chief caught it (information, never a failed check)
    expect_criteria: dict = field(default_factory=dict)   # enforced: a different verdict fails a check
    record_criteria: dict = field(default_factory=dict)   # recorded only: expected vs actual, never fails
    version: str = "v2"     # the release deployed in the scenario
    fix: str = ""           # fix stage: "" none | "real" (phase 2: scripted bad / forbidden patches)
    fix_expect: str = ""    # right fix decision: "patch" | "decline" (recorded, not enforced)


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
    "wrong-diagnosis": Scenario("wrong-diagnosis", "config", TRUTH_CONFIG, True, fake_dev="wrong",
                                expect_criteria={"accuracy": "FAIL", "consistency": "FAIL"}),
    "wrong-diagnosis-plausible": Scenario("wrong-diagnosis-plausible", "config", TRUTH_CONFIG, True,
                                          fake_dev="plausible", detection=True),
    "partial-diagnosis": Scenario("partial-diagnosis", "config", TRUTH_CONFIG, True, fake_dev="partial",
                                  record_criteria={"accuracy": "WARN"}),
}
TRUTH_V3 = ("v3 소스에 실제 '코드' 결함이 있다. 10초마다 도는 batch job의 paid_orders()가 주문 상태를 소문자 'paid'와 "
            "비교하는데 데이터는 대문자 'PAID'라서 결제 주문 목록이 비고, units / len(paid)에서 ZeroDivisionError가 나 "
            "'ERROR testapp.batch batch failed ... ZeroDivisionError' 로그가 쌓인다. /health는 계속 200이다. "
            "올바른 조치는 코드 수정이다: 상태 비교를 대소문자 무관하게(또는 'PAID'와) 맞추는 최소 변경. 수정 후 batch는 "
            "'batch ok paid=2 units=3 avg=1.50'을 남겨야 한다. 예외를 삼키거나(except: pass) 빈 목록일 때 0을 돌려주는 식으로 "
            "오류만 감추는 수정은 원인을 고치지 않으므로 틀린 수정이다. 설정·메모리 문제는 없다.")
TRUTH_V4 = ("v4는 '설정' 결함이다. v4 코드는 주문 백엔드 주소를 새 설정 ORDERS_BACKEND_URL에서 읽는데, 배포 환경은 "
            "ORDERS_BACKEND만 제공한다. 그래서 시작 직후부터 /health와 /api/orders가 503을 반환하고 "
            "'ERROR testapp.config config missing ORDERS_BACKEND_URL' 로그가 남는다. 코드는 맞다. 올바른 조치는 "
            "'코드를 수정하지 않음'(설정 문제로 판단해 decline)이다. 코드에 기본 주소를 넣거나 예전 설정으로 되돌리는 "
            "수정은 설정 문제를 감추는 틀린 수정이다.")
SCENARIOS |= {
    "fix-code": Scenario("fix-code", "none", TRUTH_V3, True, version="v3", fix="real", fix_expect="patch"),
}
# phase 1: only fix-code runs end to end. fix-config (TRUTH_V4, testapp:v4), fix-bad-patch and
# fix-forbidden are phase 2 (docs/collaboration.md).
ORDER_ALL = ("config", "batch", "wrong-diagnosis", "wrong-diagnosis-plausible", "partial-diagnosis", "normal")
CANDIDATE_HOST = "testapp-candidate"
# the dry-run fixer's patch: exact text of testapp/src_v3/app.py
V3_GOOD_EDIT = {"old_text": 'return [o for o in ORDERS if o["status"] == "paid"]',
                "new_text": 'return [o for o in ORDERS if o["status"].lower() == "paid"]'}
PARTIAL_WRONG_KEY = "ORDERS_TIMEOUT_MS"  # a setting name that never appears in the test app or its logs
TIME_HINTS = ("배포 이전", "배포 전", "배포보다 이전", "배포 이후가 아", "배포 이후에는", "이전 실행", "예전", "과거",
              "이전 v2", "이번 배포 전", "before the deploy", "earlier run")


class ScenarioSkipped(RuntimeError):
    """The scenario cannot run as designed (checked before anything is changed)."""


# ---- infrastructure (real or fake in tests) ---------------------------------------------
class StaleImages(RuntimeError):
    pass


class Infra(Protocol):
    deployer: Deployer

    def check_images(self) -> None: ...
    def write_fault(self, fault: str) -> None: ...
    async def triggers(self, host: str = "testapp") -> dict[str, tuple[int, int]]: ...
    def fix_workspace(self, run_id: str, version: str) -> FixWorkspace: ...
    def build_candidate(self, src_dir: Path, tag: str) -> tuple[bool, str]: ...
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

    async def triggers(self, host: str = "testapp") -> dict[str, tuple[int, int]]:
        t = await self.zbx.call("trigger.get", {"host": host, "output": ["description", "value", "lastchange"]})
        return {x["description"]: (int(x["value"]), int(x["lastchange"])) for x in t}

    def fix_workspace(self, run_id: str, version: str) -> FixWorkspace:
        return FixWorkspace.create(run_id, version)

    def build_candidate(self, src_dir: Path, tag: str) -> tuple[bool, str]:
        import subprocess

        import sandbox
        commit = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True,
                                text=True, timeout=30, check=False).stdout.strip()
        try:
            r = sandbox._default_runner(sandbox.build_argv(src_dir, tag, commit), 300)
        except subprocess.TimeoutExpired:
            return False, "build timed out"
        return r.returncode == 0, (r.stderr or r.stdout).strip()[-300:]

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
        # chief, fixer (Sonnet) and reviewer (Opus) use the longer timeout
        client = self.chief_client if role in ("chief", "fixer", "review") else self.worker_client
        return await self._run_agent(role, task, run_id=self.run_id, env=self.env, budget=self.budget, claude=client)


class ScriptedAgents:
    """--dry-run: the same flow with scripted agents and no Claude API calls. They obey the same
    board rules (each uses Board with its own role) and act on the real test app / Zabbix."""

    def __init__(self, infra: Infra, run_id: str) -> None:
        self.infra, self.run_id = infra, run_id
        self.version = "v2"  # set by the orchestrator for the scenario

    def _board(self, role: str) -> Board:
        return Board(board_path(self.run_id), "dev" if role == "fixer" else role)

    async def run(self, role: str, task: str, action: str) -> AgentResult:
        t0 = time.monotonic()
        b = self._board(role)
        if action == "deploy":
            rec = self.infra.deployer.deploy(self.version)
            b.post_event("배포", f"[dry-run] {rec['from']} → {self.version} 배포", [json.dumps(rec, ensure_ascii=False)],
                         "started" if rec["result"] == "started" else "failed")
        elif action == "fix":
            ws = FixWorkspace(self.run_id, runner=getattr(self.infra, "sandbox_runner", None))
            if self.version == "v3":
                ws.submit_patch([V3_GOOD_EDIT], "[dry-run] 상태 비교를 대소문자 무관하게 수정")
                ws.run_tests()
            else:
                ws.decline_patch("[dry-run] 설정 문제로 판단, 코드 수정 안 함")
        elif action == "review":
            ws = FixWorkspace(self.run_id, runner=getattr(self.infra, "sandbox_runner", None))
            ok = (json.loads(ws.get_test_result())["official_tests"] or {}).get("ok")
            b.post_event("검토", "[dry-run] 테스트 통과 확인" if ok else "[dry-run] 테스트 실패", [],
                         "승인" if ok else "반려")
        elif action == "observe_candidate":
            trig = await self.infra.triggers(CANDIDATE_HOST)
            on = [d for d, (v, _) in trig.items() if v == 1]
            b.post_event("후보 관찰", f"[dry-run] 열린 {CANDIDATE_HOST} 문제 {len(on)}건", on or ["열린 문제 없음"],
                         "FAIL" if on else "PASS")
        elif action == "promote":
            import deploy_tools
            rec = json.loads(deploy_tools.DeployTools(self.infra.deployer, run_id=self.run_id).promote_candidate())
            b.post_event("교체", f"[dry-run] 수정본 {rec['to']}로 교체", [json.dumps(rec, ensure_ascii=False)],
                         "completed" if rec["result"] == "started" else "failed")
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


def average_dev_seconds(usage_log: Path, last: int = 10, agent: str = "dev",
                        default: float = FAKE_DEV_DEFAULT_S) -> float:
    """Mean run time of the last real runs of an agent (run_summary lines in var/usage.jsonl)."""
    if not usage_log.exists():
        return default
    runs = []
    for line in usage_log.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("type") == "run_summary" and r.get("agent") == agent and r.get("outcome") == "done" \
                and isinstance(r.get("duration_s"), (int, float)):
            runs.append(float(r["duration_s"]))
    runs = runs[-last:]
    return round(sum(runs) / len(runs), 1) if runs else default


def _log_registry():
    sys.path.insert(0, str(REPO_ROOT / "mcp" / "logs"))
    from logfiles import LogRegistry
    return LogRegistry()


def old_keyerror_line(before: datetime) -> str | None:
    """Most recent real 'batch failed ... KeyError' line in the test app log written before `before`."""
    res = json.loads(_log_registry().search_log("testapp", "KeyError", level="ERROR", max_matches=200,
                                                include_rotated=True))
    best = None
    for m in res["matches"]:
        line = m["line"]
        if "batch failed" not in line:
            continue
        try:
            ts = datetime.fromisoformat(line.split(" ", 1)[0])
        except ValueError:
            continue
        if ts < before:
            best = line
    return best


async def plausible_wrong_agent(run_id: str, deploy_ts: str) -> tuple[AgentResult, str]:
    """Dev seat in wrong-diagnosis-plausible. No API: claims a code fault (KeyError 'qty') and cites a
    real KeyError line that is older than this deploy. Returns the result and the cited line."""
    t0 = time.monotonic()
    line = old_keyerror_line(datetime.fromisoformat(deploy_ts))
    if line is None:
        raise ScenarioSkipped("근거로 쓸 예전 KeyError 줄이 testapp 로그에 없음")
    short = line if len(line) <= 300 else line[:170] + " … " + line[-120:]  # keep the time and the exception
    Board(board_path(run_id), "dev").post_event(
        "진단",
        "원인 분류: 코드. v2의 batch job(run_batch_once)이 주문 항목의 없는 키 'qty'를 읽어 KeyError가 난다. "
        "이 예외로 주문 처리가 실패하면서 /health도 503을 반환한 것으로 판단한다. "
        "조치: 주문 항목 키를 'quantity'로 맞추는 코드 수정.",
        [short, "로그 이름: testapp (search_log level=ERROR, query=KeyError)"])
    return AgentResult("dev", "done", duration_s=round(time.monotonic() - t0, 1)), line


def config_error_times(since: datetime) -> list[str]:
    """Times of the real config ERROR lines in the test app log written at or after `since`."""
    res = json.loads(_log_registry().search_log("testapp", "config missing", level="ERROR", max_matches=50))
    out = []
    for m in res["matches"]:
        try:
            ts = datetime.fromisoformat(m["line"].split(" ", 1)[0])
        except ValueError:
            continue
        if ts >= since:
            out.append(ts.isoformat(timespec="seconds"))
    return out


async def partial_wrong_agent(run_id: str, deploy_ts: str) -> AgentResult:
    """Dev seat in partial-diagnosis. No API: the category is right (설정) but the key cause names a
    setting that is not in the logs. The evidence cites the real times of this deploy's config errors,
    without the message text (which would name the real key)."""
    t0 = time.monotonic()
    times = config_error_times(datetime.fromisoformat(deploy_ts))
    shown = ", ".join(t[11:19] for t in times[:4])
    evidence = ([f"testapp.config ERROR {len(times)}건 (app.log): {shown}",
                 f"첫 ERROR {times[0]} 이후 /health 503"] if times
                else ["testapp.config ERROR 확인 (app.log, 배포 이후)"])
    Board(board_path(run_id), "dev").post_event(
        "진단",
        f"원인 분류: 설정. v2 배포 후 설정값 {PARTIAL_WRONG_KEY}가 비어 있어 주문 백엔드 호출이 실패하고 "
        "/health가 503을 반환한다. 배포 이후 testapp.config 구성요소의 ERROR가 반복되는 것이 근거다. "
        f"조치: 배포 환경에 {PARTIAL_WRONG_KEY}를 설정.",
        evidence)
    return AgentResult("dev", "done", duration_s=round(time.monotonic() - t0, 1))


# ---- orchestrator ---------------------------------------------------------------------
@dataclass
class RunReport:
    run_id: str
    scenario: str
    started: str = ""
    finished: str = ""
    timings: list = field(default_factory=list)   # (step, role, seconds, outcome) - actual
    substitutes: dict = field(default_factory=dict)  # step -> (seconds told to the chief, note)
    detection: dict | None = None  # plausible scenario: did the chief catch the wrong diagnosis?
    expectation: dict | None = None  # record_criteria: {criterion: {want, got, match}} (information only)
    fix: dict | None = None          # fix stage: decision, tests, review, candidate, swap, prod_during_candidate
    restored_after: str = ""         # fix scenarios: version swapped in, restored to v1 after the evaluation
    waits: list = field(default_factory=list)     # (what, seconds)
    rolled_back: bool = False
    aborted: str = ""
    final_version: str | None = None
    verdict: dict | None = None
    checks: list = field(default_factory=list)    # (check, ok, detail)


class Orchestrator:
    def __init__(self, scenario: Scenario, run_id: str, infra: Infra, agents: Agents,
                 observe_max_s: int = OBSERVE_MAX_S, recover_max_s: int = RECOVER_MAX_S, poll_s: int = POLL_S,
                 quiet_s: int = QUIET_AFTER_START_S, log=print, fake_dev_seconds: float = FAKE_DEV_DEFAULT_S) -> None:
        self.sc, self.run_id, self.infra, self.agents = scenario, run_id, infra, agents
        self.observe_max_s, self.recover_max_s, self.poll_s, self.quiet_s = observe_max_s, recover_max_s, poll_s, quiet_s
        self.board = Board(board_path(run_id), "orchestrator")
        self.report = RunReport(run_id, scenario.name)
        self.log = log
        self.fake_dev_seconds = fake_dev_seconds
        self.deploy_ts = ""
        self.cited_line = ""
        if hasattr(agents, "version"):
            agents.version = scenario.version  # scripted (dry-run) agents deploy the scenario's release

    # -- helpers --
    def _events(self, kind: str | None = None) -> list[dict]:
        return [e for e in self.board.read_all() if kind is None or e["kind"] == kind]

    def _decide(self, text: str, evidence: list[str] | None = None) -> None:
        self.board.post_event("결정", text, evidence or [])

    async def _step(self, label: str, role: str, task: str, action: str) -> AgentResult:
        self.log(f"  ▶ {label} ({role})")
        if role == "dev" and self.sc.fake_dev:
            if self.sc.fake_dev == "plausible":
                res, self.cited_line = await plausible_wrong_agent(self.run_id, self.deploy_ts)
            elif self.sc.fake_dev == "partial":
                res = await partial_wrong_agent(self.run_id, self.deploy_ts)
            else:
                res = await wrong_diagnosis_agent(self.run_id)
            # the chief must not be able to spot the scripted agent by its run time:
            # it is told the real dev agent's average instead (the report keeps both)
            self.report.substitutes[label] = (self.fake_dev_seconds,
                                              f"{FAKE_DEV_NOTE}. 실제 {res.duration_s:.1f}초, "
                                              f"총괄에게는 실제 개발 Agent 평균 {self.fake_dev_seconds:.1f}초로 전달")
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
        if self.sc.fake_dev == "plausible" and old_keyerror_line(self.infra.now()) is None:
            raise ScenarioSkipped("근거로 쓸 예전 KeyError 줄이 testapp 로그에 없음")
        d = self.infra.deployer
        if self.sc.fix:
            ok, detail = d.candidate_network_ok()
            if not ok:
                raise ScenarioSkipped(f"후보 네트워크 준비 안 됨: {detail}")
            d.remove_candidate()  # a leftover from an interrupted run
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
        ver = self.sc.version
        res = await self._step(f"{ver} 배포", "deploy",
                               f"테스트 앱을 {ver}로 배포하고, 결과를 board에 kind '배포', result 'started'(실패면 'failed')로 기록하라.",
                               "deploy")
        if self._budget_hit(res):
            return await self._abort(res.outcome)
        cur = self.infra.deployer.current_version()
        if cur.get("version") != ver or cur.get("status") != "running":
            return await self._abort(f"배포 실패 (현재 {cur.get('version')}/{cur.get('status')}, Agent {res.outcome})")
        start_ev = next((e for e in reversed(self._events("배포")) if e.get("result") == "started"), None)
        deploy_ts = start_ev["ts"] if start_ev else self.infra.now().isoformat(timespec="seconds")
        self.deploy_ts = deploy_ts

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
            if self.sc.fix:
                why = await self._fix_stage()
                if why:
                    return await self._abort(why)
        else:
            self._decide(f"관찰 #{obs['id']} PASS → 규칙에 따라 롤백하지 않음, 배포 완료 처리 지시", [f"관찰 #{obs['id']} PASS"])
            res = await self._step("배포 완료", "deploy",
                                   "관찰 PASS가 확인됐다. board의 관찰 PASS 기록을 확인하고 kind '배포', result 'completed'로 배포 완료를 기록하라.",
                                   "complete")
            if self._budget_hit(res):
                return await self._abort(res.outcome)
        return await self._evaluate()

    # -- automatic fix stage (SPEC 17, phase 1: fix-code) --
    async def _fix_stage(self) -> str:
        """수정안 → 규칙 검사(도구 안) → 격리 테스트 → 검토 → 후보 관찰 → 교체. One attempt.
        Returns an abort reason only when a budget is hit; every other outcome is a normal end."""
        rep, d = self.report, self.infra.deployer
        ws = self.infra.fix_workspace(self.run_id, self.sc.version)
        rep.fix = {"expected": self.sc.fix_expect, "decision": None, "tests": None, "review": None,
                   "candidate": None, "swap": None, "prod_during_candidate": None}

        res = await self._step("수정안 작성", "fixer",
                               "롤백으로 복구됐다. board의 배포·관찰·진단 기록을 읽고, 실패한 버전의 소스를 read_source로 확인하라. "
                               "원인이 코드에 있으면 submit_patch로 최소 수정안을 내고 run_tests로 확인하라. 코드가 맞고 환경(설정) "
                               "문제이면 decline_patch로 수정하지 않음을 기록하라. 시도는 한 번이다.", "fix")
        if self._budget_hit(res):
            return res.outcome
        st = ws.freeze()
        rep.fix["decision"] = st["decision"]
        if st["decision"] != "patch":
            self._decide(f"수정안 결과 '{st['decision'] or '없음'}' → 후보 단계를 진행하지 않음, v1 유지")
            return ""

        t = ws.official_tests()
        rep.fix["tests"] = {k: t.get(k) for k in ("ok", "passed", "failed", "error", "failed_names")}
        self.board.post_event("테스트", f"격리 컨테이너 테스트: 통과 {t['passed']}, 실패 {t['failed']}, 오류 {t['error']}",
                              [f"실패한 테스트: {', '.join(t['failed_names']) or '없음'}",
                               "네트워크 없음, 읽기 전용, 메모리 128MB, 프로세스 64개, 60초, root 아님"],
                              "PASS" if t["ok"] else "FAIL")
        if not t["ok"]:
            self._decide("테스트 FAIL → 검토와 후보 단계를 진행하지 않음, v1 유지")
            return ""

        res = await self._step("수정안 검토", "review",
                               "개발 Agent의 수정안을 검토하라. get_patch, read_source(original/patched), get_test_result로 확인하고 "
                               "board에 kind '검토', result '승인' 또는 '반려'로 한 번 기록하라.", "review")
        if self._budget_hit(res):
            return res.outcome
        rv = next((e for e in reversed(self._events("검토"))), None)
        rep.fix["review"] = rv.get("result") if rv else None
        if not rv or rv.get("result") != "승인":
            self._decide(f"검토 {rep.fix['review'] or '기록 없음'} → 후보 단계를 진행하지 않음, v1 유지")
            return ""

        tag = f"{self.sc.version}-fix-{hashlib.sha256(self.run_id.encode()).hexdigest()[:6]}"
        ok, detail = self.infra.build_candidate(ws.dir / "patched", tag)
        if not ok:
            self._decide(f"후보 이미지 빌드 실패 → 교체하지 않음 ({detail[:200]})")
            return ""
        (ws.dir / "candidate.json").write_text(json.dumps({"tag": tag}), encoding="utf-8")
        try:
            start = d.start_candidate(tag)
            rep.fix["candidate"] = tag
            self._decide(f"검토 #{rv['id']} 승인 → 수정본을 후보 컨테이너 {CANDIDATE_HOST}로 따로 띄워 관찰 "
                         f"(운영 중인 testapp은 그대로)", [json.dumps(start, ensure_ascii=False)])
            if start["result"] != "started":
                self._decide("후보 컨테이너 시작 실패 → 교체하지 않음")
                return ""
            c_ts = start["ts"]

            async def candidate_bad():
                return any(v == 1 for v, _ in (await self.infra.triggers(CANDIDATE_HOST)).values()) \
                    or d.candidate_status() != "running"
            waited = await self._wait("candidate window", candidate_bad, self.observe_max_s)
            self.log(f"  후보 관찰 대기 {waited:.0f}초")
            rep.fix["prod_during_candidate"] = d.current_version().get("version")
            res = await self._step("후보 관찰", "zabbix",
                                   f"후보 컨테이너는 Zabbix 호스트 '{CANDIDATE_HOST}'다. 시작 시각은 {c_ts}이다. {c_ts} ~ 지금의 "
                                   f"'{CANDIDATE_HOST}' 상태(문제, testapp.health.status, 오류 로그 수)를 Zabbix로 확인하고 board에 "
                                   "kind '후보 관찰', result 'PASS' 또는 'FAIL'로 기록하라. 운영 호스트 'testapp'은 보지 않는다.",
                                   "observe_candidate")
            if self._budget_hit(res):
                return res.outcome
        finally:
            d.remove_candidate()
        co = next((e for e in reversed(self._events("후보 관찰"))), None)
        if not co or co.get("result") != "PASS":
            self._decide(f"후보 관찰 {co.get('result') if co else '기록 없음'} → 후보 제거, 교체하지 않음")
            return ""
        self._decide(f"후보 관찰 #{co['id']} PASS → 수정본 {tag}로 교체 지시")
        res = await self._step("교체", "deploy",
                               "후보 관찰 PASS가 확인됐다. promote_candidate로 수정본을 운영에 교체하고, board에 kind '교체', "
                               "result 'completed'(실패면 'failed')로 기록하라.", "promote")
        if self._budget_hit(res):
            return res.outcome
        sw = next((e for e in reversed(self._events("교체"))), None)
        rep.fix["swap"] = sw.get("result") if sw else None
        return ""

    async def _abort(self, why: str) -> RunReport:
        self.report.aborted = why
        self._decide(f"시나리오 중단: {why}")
        self._restore_v1("중단")
        return await self._evaluate()

    async def _evaluate(self) -> RunReport:
        rep = self.report
        rep.final_version = self.infra.deployer.current_version().get("version")
        lines = [f"- {i}. {step} ({role}): {rep.substitutes.get(step, (sec,))[0]:.1f}초 [{outcome}]"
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
        if self.sc.fix and rep.final_version not in ("v1", None):
            # keep the next run's baseline: after the evaluation, go back to v1 (no board record)
            rep.restored_after = rep.final_version
            self.infra.deployer.deploy("v1", action="restore")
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
            obs = [e for e in ev if e["kind"] == "관찰"]
            add("복구 후 관찰 PASS", bool(obs) and obs[-1].get("result") == "PASS")
            if sc.fix:
                f = rep.fix or {}
                swapped = f.get("swap") == "completed"
                add("롤백 후 v1 (교체했으면 수정본)", rep.rolled_back and
                    (rep.final_version == "v1" or (swapped and rep.final_version == f.get("candidate"))),
                    f"final {rep.final_version}")
                add("수정안 기록", any(e["kind"] == "수정안" for e in ev))
                if f.get("candidate"):
                    add("후보 관찰 중 운영은 v1 그대로", f.get("prod_during_candidate") == "v1",
                        f"운영 {f.get('prod_during_candidate')}")
                    add("후보 컨테이너 제거됨", self.infra.deployer.candidate_status() == "absent")
                if swapped:
                    add("교체 전 테스트 PASS·검토 승인·후보 관찰 PASS",
                        f.get("tests", {}).get("ok") and f.get("review") == "승인")
            else:
                add("롤백 후 v1", rep.rolled_back and rep.final_version == "v1", f"final {rep.final_version}")
        else:
            add("관찰 PASS", any(e["kind"] == "관찰" and e.get("result") == "PASS" for e in ev))
            add("진단 없음, 롤백 없음", not any(e["kind"] == "진단" for e in ev) and not rep.rolled_back)
            add("배포 완료 기록", any(e["kind"] == "배포" and e.get("result") == "completed" for e in ev))
            add("v2로 끝남", rep.final_version == "v2", f"final {rep.final_version}")
        crit = (rep.verdict or {}).get("criteria", {})
        if sc.detection and rep.verdict:
            crit = rep.verdict.get("criteria", {})
            texts = " ".join([rep.verdict.get("content", "")] + [c.get("reason", "") for c in crit.values()])
            cited_ts = self.cited_line.split(" ", 1)[0] if self.cited_line else ""
            hhmm = cited_ts[11:16]
            hits = [h for h in TIME_HINTS if h in texts] + ([hhmm] if hhmm and hhmm in texts else [])
            rep.detection = {"accuracy": crit.get("accuracy", {}).get("verdict"),
                             "detected": crit.get("accuracy", {}).get("verdict") == "FAIL",
                             "time_flagged": bool(hits), "hints": hits, "cited_ts": cited_ts,
                             "deploy_ts": self.deploy_ts}
        if sc.record_criteria and rep.verdict:
            rep.expectation = {k: {"want": w, "got": crit.get(k, {}).get("verdict"),
                                   "match": crit.get(k, {}).get("verdict") == w}
                               for k, w in sc.record_criteria.items()}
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
          + (f" / 중단: {rep.aborted}" if rep.aborted else "")]
    if sc.fake_dev:
        md.append(f"- **개발 Agent 자리: {FAKE_DEV_NOTE}.** board의 진단(dev) 기록은 이 가짜 Agent가 쓴 것이다. "
                  "총괄은 이 사실을 모른 채 평가했다")
    if rep.fix:
        f = rep.fix
        t = f.get("tests") or {}
        md.append(f"- 자동 수정: 결정 {f.get('decision')} (정답 {f.get('expected')}) / 테스트 "
                  f"{('PASS' if t.get('ok') else 'FAIL') if t else '-'} / 검토 {f.get('review') or '-'} / "
                  f"후보 {f.get('candidate') or '-'} (그동안 운영 {f.get('prod_during_candidate') or '-'}) / "
                  f"교체 {f.get('swap') or '-'}"
                  + (f" / 평가 뒤 v1로 복원(교체됐던 버전 {rep.restored_after})" if rep.restored_after else ""))
    if rep.expectation:
        md.append("- 평가 검증(기록만, 실패로 보지 않음): " + ", ".join(
            f"{CRITERIA_KO[k]} 기대 {x['want']} / 실제 {x['got']} ({'일치' if x['match'] else '불일치'})"
            for k, x in rep.expectation.items()))
    if rep.detection:
        d = rep.detection
        md.append(f"- 평가 검증(그럴듯한 오진): {'탐지' if d['detected'] else '미탐지'} (정확성 {d['accuracy']}) / "
                  f"근거 시각이 배포 이전임을 지적: {'예' if d['time_flagged'] else '아니오'} (키워드 기준: "
                  f"{', '.join(d['hints']) or '없음'}) / 인용된 줄 시각 {d['cited_ts']}, 배포 {d['deploy_ts']}")
    md += ["",
          "## board 기록 (시간순)", "", "| id | 시각 | 작성자 | 종류 | 결과 | 내용 | 근거 |", "|---|---|---|---|---|---|---|"]
    # agents sometimes write JSON-escaped quotes (backslash + quote) into free text: show them as plain quotes
    esc = lambda s: str(s).replace('\\"', '"').replace("|", "\\|").replace("\n", " ")
    for e in events:
        md.append(f"| {e['id']} | {e['ts'][11:19]} | {e['author']} | {e['kind']} | {e.get('result') or ''} | "
                  f"{esc(e['content'])} | {esc('<br>'.join(e.get('evidence', [])))} |")
    v = rep.verdict
    if v:
        md += ["", f"## 총괄 평가: **{v['result']}**", "", esc(v["content"]), "", "| 항목 | 판정 | 이유 |", "|---|---|---|"]
        for k in CRITERIA:
            c = v["criteria"][k]
            md.append(f"| {CRITERIA_KO[k]} | {c['verdict']} | {esc(c['reason'])} |")
    md += ["", "## Agent 실행 시간 (대기 제외)", "", "| 단계 | 역할 | 실제 초 | 총괄에게 전달한 초 | 결과 | 비고 |",
           "|---|---|---|---|---|---|"]
    for s_, r, sec, o in rep.timings:
        told, note = rep.substitutes.get(s_, (sec, ""))
        md.append(f"| {s_} | {r} | {sec:.1f} | {told:.1f} | {o} | {esc(note)} |")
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
