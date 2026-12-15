#!/usr/bin/env python3
"""Run a bad-deploy scenario with the four agents (SPEC 5/6) and show the board live.

  .venv/bin/python scripts/run_scenario.py --scenario config|batch|normal|wrong-diagnosis|all
                                           [--dry-run] [--save] [--observe-max 180]

--dry-run  scripted agents, no Claude API calls; real test app, real Zabbix (flow test)
--save     write the run report to var/runs/<run_id>.md (gitignored; copy to docs/runs to publish)
Limits: per-agent limits in agents/common/roles.py; scenario limit SCENARIO_MAX_API_CALLS (default 30,
4 reserved for the chief) and SCENARIO_MAX_INPUT_TOKENS (default 300000), read from .env.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import resource
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "agents"))

from common.budget import ScenarioBudget  # noqa: E402
from common.envfile import load_env  # noqa: E402
from common.usage_log import UsageLog  # noqa: E402
import orchestrator as orch  # noqa: E402

KST = timezone(timedelta(hours=9))
RUNS_DIR = REPO_ROOT / "var" / "runs"  # gitignored; reviewed copies go to docs/runs


async def run_one(name: str, args, env: dict[str, str]) -> bool:
    sc = orch.SCENARIOS[name]
    run_id = f"{datetime.now(KST):%Y%m%d-%H%M%S}-{name}-{secrets.token_hex(2)}"
    infra = orch.RealInfra(env)
    budget = ScenarioBudget(int(env.get("SCENARIO_MAX_API_CALLS", "30")), 4,
                            int(env.get("SCENARIO_MAX_INPUT_TOKENS", "300000")))
    agents = orch.ScriptedAgents(infra, run_id) if args.dry_run else orch.RealAgents(env, run_id, budget)
    o = orch.Orchestrator(sc, run_id, infra, agents, observe_max_s=args.observe_max)

    stop = asyncio.Event()
    follower = asyncio.create_task(orch.follow_board(orch.board_path(run_id), stop))
    try:
        rep = await o.run()
    finally:
        stop.set()
        await follower

    peak_self = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    peak_child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024
    UsageLog(run_id, "orchestrator", "-").record_summary(
        "aborted" if rep.aborted else "done", 0, scenario=name, dry_run=args.dry_run,
        scenario_api_calls=budget.api_calls, scenario_input_tokens=budget.input_tokens,
        scenario_output_tokens=budget.output_tokens, by_role=budget.by_role,
        timings=rep.timings, waits=rep.waits, peak_rss_mb_orchestrator=peak_self, peak_rss_mb_children=peak_child)

    print(f"\n■ 결과 {run_id}: 평가 {(rep.verdict or {}).get('result', '없음')}"
          f" | 롤백 {'함' if rep.rolled_back else '안 함'} | 최종 버전 {rep.final_version}"
          + (f" | 중단: {rep.aborted}" if rep.aborted else ""))
    for step, role, sec, outcome in rep.timings:
        print(f"  {step:<12} {role:<7} {sec:6.1f}초  {outcome}")
    print(f"  대기(제외): " + ", ".join(f"{w} {s:.0f}초" for w, s in rep.waits))
    print(f"  API 호출 {budget.api_calls}회, 토큰 입력 {budget.input_tokens} / 출력 {budget.output_tokens}")
    for role, r in budget.by_role.items():
        print(f"    {role:<7} 호출 {r['api_calls']:>2}  입력 {r['input_tokens']:>7}  출력 {r['output_tokens']:>6}  응답 모델 {', '.join(r['models'])}")
    print(f"  최대 RSS: 오케스트레이터 {peak_self}MB, 하위 프로세스 {peak_child}MB")
    all_ok = True
    for n, ok, d in rep.checks:
        all_ok &= ok
        print(f"  [{'통과' if ok else '실패'}] {n} {d}")

    if args.save:
        RUNS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        out = RUNS_DIR / f"{run_id}.md"
        events = orch.Board(orch.board_path(run_id), "orchestrator").read_all()
        out.write_text(orch.report_markdown(rep, sc, events, budget), encoding="utf-8")
        print(f"  저장: {out.relative_to(REPO_ROOT)}")
    return all_ok


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True, choices=[*orch.SCENARIOS, "all"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--observe-max", type=int, default=orch.OBSERVE_MAX_S)
    args = ap.parse_args()
    env = load_env()
    if not args.dry_run and not env.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY가 .env에 없습니다.", file=sys.stderr)
        return 2
    names = orch.ORDER_ALL if args.scenario == "all" else (args.scenario,)
    results = {}
    for n in names:
        try:
            results[n] = await run_one(n, args, env)
        except orch.StaleImages as e:
            print(f"시작하지 않음: 테스트 앱 이미지가 현재 코드와 다릅니다. {e}", file=sys.stderr)
            return 3
    print("\n" + json.dumps({"checks_passed": results}, ensure_ascii=False))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
