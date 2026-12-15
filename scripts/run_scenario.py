#!/usr/bin/env python3
"""Run a bad-deploy scenario with the four agents (SPEC 5/6) and show the board live.

  .venv/bin/python scripts/run_scenario.py --scenario config|batch|normal|wrong-diagnosis|all
                                           [--dry-run] [--save] [--observe-max 180]

--dry-run  scripted agents, no Claude API calls; real test app, real Zabbix (flow test)
--save     write the run report to var/runs/<run_id>.md (gitignored; copy to docs/runs to publish)
Limits: per-agent limits in agents/common/roles.py; scenario limit SCENARIO_MAX_API_CALLS (default 30,
4 reserved for the chief) and SCENARIO_MAX_INPUT_TOKENS (default 300000), read from .env; fix scenarios
use SCENARIO_FIX_MAX_API_CALLS (default 45) and SCENARIO_FIX_MAX_INPUT_TOKENS (default 500000).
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
from common.usage_log import LOG_PATH, UsageLog  # noqa: E402
import evaluation  # noqa: E402
import orchestrator as orch  # noqa: E402

KST = timezone(timedelta(hours=9))
RUNS_DIR = REPO_ROOT / "var" / "runs"  # gitignored; reviewed copies go to docs/runs


def mem_available_mb() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return None


def per_run_limits(env: dict[str, str], name: str = "") -> tuple[int, int]:
    """(calls, input tokens) for one run. Fix scenarios add the fixer (8 calls) and the reviewer
    (5 calls) plus the candidate observation and the swap, so they have their own, higher limits."""
    if name and orch.SCENARIOS[name].fix:
        return (int(env.get("SCENARIO_FIX_MAX_API_CALLS", "45")),
                int(env.get("SCENARIO_FIX_MAX_INPUT_TOKENS", "500000")))
    return int(env.get("SCENARIO_MAX_API_CALLS", "30")), int(env.get("SCENARIO_MAX_INPUT_TOKENS", "300000"))


def observed_runs(log_path: Path) -> list[tuple[int, int]]:
    """(api calls, input tokens) of earlier real scenario runs, from the orchestrator run_summary rows."""
    out = []
    if not log_path.exists():
        return out
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("type") == "run_summary" and r.get("agent") == "orchestrator" and r.get("dry_run") is False \
                and isinstance(r.get("scenario_input_tokens"), int):
            out.append((int(r.get("scenario_api_calls") or 0), r["scenario_input_tokens"]))
    return out


def empty_record(name: str, rnd: int, status: str, note: str, run_id: str = "-") -> dict:
    return {"scenario": name, "round": rnd, "run_id": run_id, "status": status, "note": note, "verdict": None,
            "criteria": {}, "verdict_content": "", "diagnosis": "", "diagnosis_correct": None, "detection": None,
            "expectation": None,
            "checks_ok": 0, "checks_total": 0, "api_calls": 0, "input_tokens": 0, "output_tokens": 0,
            "by_role": {}, "agent_seconds": 0.0, "elapsed_s": 0.0, "rolled_back": False, "final_version": None,
            "cost_usd": 0.0}


async def run_one(name: str, args, env: dict[str, str], rnd: int = 1,
                  limits: tuple[int, int] | None = None) -> dict:
    sc = orch.SCENARIOS[name]
    t_start = datetime.now(KST)
    run_id = f"{datetime.now(KST):%Y%m%d-%H%M%S}-{name}-{secrets.token_hex(2)}"
    infra = orch.RealInfra(env)
    calls_cap, tokens_cap = limits or per_run_limits(env, name)
    budget = ScenarioBudget(calls_cap, 4, tokens_cap)
    agents = orch.ScriptedAgents(infra, run_id) if args.dry_run else orch.RealAgents(env, run_id, budget)
    fake_s = orch.average_dev_seconds(LOG_PATH) if sc.fake_dev else orch.FAKE_DEV_DEFAULT_S
    o = orch.Orchestrator(sc, run_id, infra, agents, observe_max_s=args.observe_max, fake_dev_seconds=fake_s)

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
        note = rep.substitutes.get(step, (None, ""))[1]
        print(f"  {step:<12} {role:<7} {sec:6.1f}초  {outcome}" + (f"  ← {note}" if note else ""))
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
    if rep.detection:
        d = rep.detection
        print(f"  평가 검증(그럴듯한 오진): {'탐지' if d['detected'] else '미탐지'} (정확성 {d['accuracy']}), "
              f"근거 시각 지적 {'예' if d['time_flagged'] else '아니오'} (키워드: {', '.join(d['hints']) or '없음'})")

    if rep.fix:
        print("  자동 수정: " + ", ".join(f"{k}={v}" for k, v in rep.fix.items())
              + (f", 평가 뒤 v1로 복원(교체됐던 {rep.restored_after})" if rep.restored_after else ""))
    if rep.expectation:
        print("  평가 검증(기록만): " + ", ".join(f"{k} 기대 {x['want']} / 실제 {x['got']}"
                                            for k, x in rep.expectation.items()))

    events = orch.Board(orch.board_path(run_id), "orchestrator").read_all()
    diag =next((e["content"] for e in events if e["kind"] == "진단"), "")
    v = rep.verdict or {}
    return {"scenario": name, "round": rnd, "run_id": run_id, "status": "aborted" if rep.aborted else "done",
            "note": rep.aborted or ("" if all_ok else "확인 항목 실패: " + ", ".join(n for n, ok, _ in rep.checks if not ok)),
            "verdict": v.get("result"), "criteria": v.get("criteria", {}), "verdict_content": v.get("content", ""),
            "diagnosis": diag, "diagnosis_correct": None if sc.fake_dev else evaluation.diagnosis_correct(sc.fault, diag),
            "detection": rep.detection, "expectation": rep.expectation, "fix": rep.fix, "checks_ok": sum(ok for _, ok, _ in rep.checks), "checks_total": len(rep.checks),
            "api_calls": budget.api_calls, "input_tokens": budget.input_tokens, "output_tokens": budget.output_tokens,
            "by_role": budget.by_role, "agent_seconds": round(sum(sec for _, _, sec, _ in rep.timings), 1),
            "elapsed_s": round((datetime.now(KST) - t_start).total_seconds()), "rolled_back": rep.rolled_back,
            "final_version": rep.final_version, "cost_usd": round(evaluation.cost_usd(budget.by_role), 5)}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True, choices=[*orch.SCENARIOS, "all"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--observe-max", type=int, default=orch.OBSERVE_MAX_S)
    ap.add_argument("--repeat", type=int, default=1, help="rounds; each round runs every chosen scenario once")
    ap.add_argument("--max-total-calls", type=int, default=None, help="all runs together (default TOTAL_MAX_API_CALLS or 330)")
    ap.add_argument("--max-total-input-tokens", type=int, default=None,
                    help="all runs together (default TOTAL_MAX_INPUT_TOKENS or 1300000)")
    args = ap.parse_args()
    env = load_env()
    if not args.dry_run and not env.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY가 .env에 없습니다.", file=sys.stderr)
        return 2
    names = orch.ORDER_ALL if args.scenario == "all" else (args.scenario,)
    plan = [(rnd, n) for rnd in range(1, max(1, args.repeat) + 1) for n in names]
    max_calls = args.max_total_calls or int(env.get("TOTAL_MAX_API_CALLS", "330"))
    max_tokens = args.max_total_input_tokens or int(env.get("TOTAL_MAX_INPUT_TOKENS", "1300000"))
    calls_cap, tokens_cap = per_run_limits(env)
    meta = {"started": datetime.now(KST).isoformat(timespec="seconds"), "repeat": max(1, args.repeat),
            "dry_run": args.dry_run, "max_total_calls": max_calls, "max_total_input_tokens": max_tokens,
            "per_run_calls": calls_cap, "per_run_input_tokens": tokens_cap, "mem_before_mb": mem_available_mb()}
    stamp = f"{datetime.now(KST):%Y%m%d-%H%M%S}"
    records: list[dict] = []
    history = observed_runs(LOG_PATH)
    code = 0

    def write_summary() -> None:
        if not (args.save and len(plan) > 1):
            return
        meta.update(finished=datetime.now(KST).isoformat(timespec="seconds"), mem_after_mb=mem_available_mb())
        RUNS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        (RUNS_DIR / f"eval-summary-{stamp}.json").write_text(
            json.dumps({"meta": meta, "records": records}, ensure_ascii=False, indent=1), encoding="utf-8")
        (RUNS_DIR / f"eval-summary-{stamp}.md").write_text(evaluation.summary_markdown(records, meta), encoding="utf-8")

    stop_reason = ""
    for rnd, n in plan:
        if stop_reason:
            records.append(empty_record(n, rnd, "skipped", stop_reason))
            continue
        used_calls = sum(r["api_calls"] for r in records)
        used_tokens = sum(r["input_tokens"] for r in records)
        left_calls, left_tokens = max_calls - used_calls, max_tokens - used_tokens
        seen = history + [(r["api_calls"], r["input_tokens"]) for r in records if r["status"] in ("done", "aborted")]
        run_calls, run_tokens = per_run_limits(env, n)
        need_calls, need_tokens = evaluation.start_need(seen, (run_calls, run_tokens))
        if not args.dry_run and (left_calls < need_calls or left_tokens < need_tokens):
            stop_reason = (f"전체 상한: 남은 {left_calls}회/{left_tokens:,} 토큰 < 시작 조건 "
                           f"{need_calls}회/{need_tokens:,} (실측 최대 사용량의 1.5배)")
            print(f"\n건너뜀(상한): {stop_reason}")
            records.append(empty_record(n, rnd, "skipped", stop_reason))
            continue
        # the run's own budget never goes past what is left, so the overall limits still hold
        limits = (min(run_calls, left_calls), min(run_tokens, left_tokens))
        print(f"\n=== {rnd}회차 {n} ({len(records) + 1}/{len(plan)})")
        try:
            records.append(await run_one(n, args, env, rnd, limits))
        except orch.StaleImages as e:
            print(f"시작하지 않음: 테스트 앱 이미지가 현재 코드와 다릅니다. {e}", file=sys.stderr)
            stop_reason, code = "테스트 앱 이미지가 현재 코드와 다름", 3
            records.append(empty_record(n, rnd, "skipped", stop_reason))
        except orch.ScenarioSkipped as e:
            print(f"건너뜀: {e}", file=sys.stderr)
            records.append(empty_record(n, rnd, "skipped", str(e)))
            code = code or 4
        except Exception as e:  # unexpected: stop the remaining runs, the finally below restores v1
            print(f"오류로 중단: {type(e).__name__}: {e}", file=sys.stderr)
            stop_reason, code = f"앞선 실행 오류 ({type(e).__name__})", 5
            records.append(empty_record(n, rnd, "error", f"{type(e).__name__}: {e}"))
        write_summary()

    if len(plan) > 1 or stop_reason:
        dep = orch.RealInfra(env).deployer
        if dep.current_version().get("version") != "v1":
            print("v1로 복구:", dep.deploy("v1").get("result"))
    write_summary()
    ok = {f"{r['round']}:{r['scenario']}": r["checks_ok"] == r["checks_total"] and r["status"] == "done"
          for r in records if r["status"] != "skipped"}
    print("\n" + json.dumps({"checks_passed": ok, "skipped": sum(r["status"] == "skipped" for r in records),
                             "api_calls": sum(r["api_calls"] for r in records),
                             "input_tokens": sum(r["input_tokens"] for r in records),
                             "output_tokens": sum(r["output_tokens"] for r in records),
                             "cost_usd": round(sum(r["cost_usd"] for r in records), 4)}, ensure_ascii=False))
    if args.save and len(plan) > 1:
        print(f"요약: var/runs/eval-summary-{stamp}.md")
    return code or (0 if all(ok.values()) else 1)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
