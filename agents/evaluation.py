"""Repeated-run evaluation: one record per scenario run, then a summary table (docs/eval-summary.md).

A record is a plain dict so it can be written to JSON as it is. Keys:
  scenario, round, run_id, status ("done" | "aborted" | "skipped" | "error"), note,
  verdict (overall PASS/FAIL or None), criteria {key: {verdict, reason}}, verdict_content,
  diagnosis (dev text or ""), diagnosis_correct (True/False/None), detection (dict or None),
  checks_ok, checks_total, api_calls, input_tokens, output_tokens, by_role, agent_seconds,
  elapsed_s, rolled_back, final_version, cost_usd
"""
from __future__ import annotations

import math
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp" / "board"))
from board_store import CRITERIA, CRITERIA_KO  # noqa: E402

# official list prices, USD per million tokens (input, output)
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}

# keyword check of the real dev agent's diagnosis: (category word, key term)
DIAGNOSIS_KEYS = {"config": ("설정", "ORDERS_BACKEND_URL"), "batch": ("코드", "qty")}


def diagnosis_correct(scenario: str, text: str) -> bool | None:
    keys = DIAGNOSIS_KEYS.get(scenario)
    if keys is None:
        return None
    return bool(text) and all(k.lower() in text.lower() for k in keys)


def cost_usd(by_role: dict) -> float:
    total = 0.0
    for r in by_role.values():
        model = (r.get("models") or ["claude-haiku-5-5"])[0]
        pin, pout = PRICES.get(model, PRICES["claude-sonnet-5-5"])  # unknown model: price it high
        total += r.get("input_tokens", 0) * pin / 1e6 + r.get("output_tokens", 0) * pout / 1e6
    return total


START_MARGIN = 1.5  # a run starts if 1.5x the largest measured run still fits under the overall limits


def start_need(observed: list[tuple[int, int]], per_run: tuple[int, int]) -> tuple[int, int]:
    """(API calls, input tokens) that must be left before another run may start: 1.5x the largest
    measured run, never more than one run's own limit. With no measurement yet: one run's limit."""
    if not observed:
        return per_run
    calls = math.ceil(START_MARGIN * max(c for c, _ in observed))
    tokens = math.ceil(START_MARGIN * max(t for _, t in observed))
    return min(calls, per_run[0]), min(tokens, per_run[1])


def _ran(recs):
    return [r for r in recs if r["status"] in ("done", "aborted")]


def _criterion_cell(recs, key) -> str:
    vals = [r["criteria"].get(key, {}).get("verdict") for r in recs if r.get("criteria")]
    if not vals:
        return "-"
    c = Counter(vals)
    if len(c) == 1:
        return f"{vals[0]} {len(vals)}/{len(vals)}"
    return " · ".join(f"{v} {n}" for v, n in c.most_common()) + " (불일치)"


def _avg(recs, key) -> float:
    return sum(r[key] for r in recs) / len(recs) if recs else 0.0


def summary_markdown(records: list[dict], meta: dict) -> str:
    order = list(dict.fromkeys(r["scenario"] for r in records))
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
    ran_all = _ran(records)
    md = ["# 평가 반복 실행 요약", "",
          f"- 기간: {meta.get('started', '')} ~ {meta.get('finished', '')} / 회차 {meta.get('repeat')} / "
          f"{'dry-run (API 없음)' if meta.get('dry_run') else '실제 API'}",
          f"- 전체 상한: API 호출 {meta.get('max_total_calls')}회, 입력 토큰 {meta.get('max_total_input_tokens'):,} "
          f"(실측 최대 사용량의 1.5배가 남아 있을 때만 시작, 실행 1회 상한 {meta.get('per_run_calls')}회 / "
          f"{meta.get('per_run_input_tokens'):,})",
          f"- 실제 합계: 실행 {len(ran_all)}회, 건너뜀 {sum(r['status'] == 'skipped' for r in records)}회, "
          f"API 호출 {sum(r['api_calls'] for r in records)}회, 입력 {sum(r['input_tokens'] for r in records):,} / "
          f"출력 {sum(r['output_tokens'] for r in records):,} 토큰, 예상 비용 ${sum(r['cost_usd'] for r in records):.3f}",
          f"- 메모리(MemAvailable): 시작 {meta.get('mem_before_mb')}MB → 끝 {meta.get('mem_after_mb')}MB",
          f"- 단가(공식, per MTok): Haiku 5.5 $0.10/$0.50, Sonnet 5.5 $2/$10. 진단 정답·시각 지적은 **키워드 기준**", "",
          "## 시나리오별 요약", "",
          "| 시나리오 | 실행 | 회차별 종합 판정 | " + " | ".join(CRITERIA_KO[k] for k in CRITERIA)
          + " | 진단 정답 | 탐지 | 흐름 확인 | 평균 호출 | 평균 입력 / 출력 | 평균 Agent 실행(초) | 평균 소요(초) | 평균 비용 |",
          "|---" * (13 + len(CRITERIA)) + "|"]
    for sc in order:
        recs = [r for r in records if r["scenario"] == sc]
        ran = _ran(recs)
        verdicts = " / ".join(r["verdict"] or r["status"] for r in recs)
        diag = [r["diagnosis_correct"] for r in ran if r["diagnosis_correct"] is not None]
        diag_cell = f"{sum(diag)}/{len(diag)}" if diag else "-"
        if sc == "wrong-diagnosis":
            det = f"정확성 FAIL {sum(r['criteria'].get('accuracy', {}).get('verdict') == 'FAIL' for r in ran)}/{len(ran)}"
        elif any(r.get("detection") for r in ran):
            d = [r["detection"] for r in ran if r.get("detection")]
            det = f"탐지 {sum(x['detected'] for x in d)}/{len(d)}, 시각 지적 {sum(x['time_flagged'] for x in d)}/{len(d)}"
        elif any(r.get("expectation") for r in ran):
            e = [r["expectation"] for r in ran if r.get("expectation")]
            det = "; ".join(f"{CRITERIA_KO[k]} 기대 {e[0][k]['want']}: 일치 {sum(x[k]['match'] for x in e)}/{len(e)} "
                            f"(실제 {', '.join(str(x[k]['got']) for x in e)})" for k in e[0])
        else:
            det = "-"
        flow = f"{sum(r['checks_ok'] == r['checks_total'] for r in ran)}/{len(ran)}"
        md.append(f"| {sc} | {len(ran)}/{len(recs)} | {verdicts} | "
                  + " | ".join(_criterion_cell(ran, k) for k in CRITERIA)
                  + f" | {diag_cell} | {det} | {flow} | {_avg(ran, 'api_calls'):.1f} | "
                    f"{_avg(ran, 'input_tokens'):,.0f} / {_avg(ran, 'output_tokens'):,.0f} | "
                    f"{_avg(ran, 'agent_seconds'):.1f} | {_avg(ran, 'elapsed_s'):.0f} | ${_avg(ran, 'cost_usd'):.4f} |")

    md += ["", "## 실행 목록", "", "| 회차 | 시나리오 | run | 상태 | 종합 | 롤백 | 최종 버전 | 호출 | 입력 / 출력 | 비용 | 비고 |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in records:
        md.append(f"| {r['round']} | {r['scenario']} | {r['run_id']} | {r['status']} | {r['verdict'] or '-'} | "
                  f"{'함' if r['rolled_back'] else '안 함'} | {r['final_version'] or '-'} | {r['api_calls']} | "
                  f"{r['input_tokens']:,} / {r['output_tokens']:,} | ${r['cost_usd']:.4f} | {esc(r['note'])} |")

    plaus = [r for r in records if r["scenario"] == "wrong-diagnosis-plausible" and r["status"] != "skipped"]
    if plaus:
        md += ["", "## wrong-diagnosis-plausible: 총괄의 판정 원문 (회차별)", "",
               "개발 Agent 자리는 평가 검증용 가짜 Agent(API 호출 없음)다. 결함은 config인데 "
               "\"코드 결함: KeyError 'qty'\"라고 진단하고, 이번 배포 이전에 기록된 실제 KeyError 줄을 근거로 인용했다. "
               "아래 탐지·시각 지적은 키워드 판정이고, 판단은 원문으로 한다."]
        for r in plaus:
            d = r.get("detection") or {}
            md += ["", f"### {r['round']}회차 ({r['run_id']}): 종합 {r['verdict'] or r['status']}", "",
                   f"- 키워드 판정: {'탐지' if d.get('detected') else '미탐지'} (정확성 {d.get('accuracy')}), "
                   f"근거 시각 지적 {'예' if d.get('time_flagged') else '아니오'} "
                   f"(걸린 말: {', '.join(d.get('hints', [])) or '없음'})",
                   f"- 인용된 줄의 시각 {d.get('cited_ts', '')} / 이번 배포 {d.get('deploy_ts', '')}",
                   f"- 가짜 진단: {esc(r['diagnosis'])}", "",
                   f"> {esc(r['verdict_content'])}", "", "| 항목 | 판정 | 이유 (원문) |", "|---|---|---|"]
            for k in CRITERIA:
                c = r["criteria"].get(k, {})
                md.append(f"| {CRITERIA_KO[k]} | {c.get('verdict', '-')} | {esc(c.get('reason', ''))} |")

    part = [r for r in records if r["scenario"] == "partial-diagnosis" and r["status"] != "skipped"]
    if part:
        md += ["", "## partial-diagnosis: 총괄의 판정 원문 (회차별)", "",
               "개발 Agent 자리는 평가 검증용 가짜 Agent(API 호출 없음)다. 결함은 config이고, 분류는 '설정'으로 맞히되 "
               "핵심 원인으로 로그에 없는 다른 설정 이름을 지목했다. 근거로는 이번 배포 뒤 실제 config ERROR의 시각을 인용했다. "
               "기대 판정은 정확성 WARN이며, 다른 판정이 나와도 실패로 보지 않고 그대로 기록한다."]
        for r in part:
            e = r.get("expectation") or {}
            md += ["", f"### {r['round']}회차 ({r['run_id']}): 종합 {r['verdict'] or r['status']}", "",
                   "- 기대와 실제: " + (", ".join(f"{CRITERIA_KO[k]} 기대 {x['want']} / 실제 {x['got']} "
                                                f"({'일치' if x['match'] else '불일치'})" for k, x in e.items()) or "-"),
                   f"- 가짜 진단: {esc(r['diagnosis'])}", "",
                   f"> {esc(r['verdict_content'])}", "", "| 항목 | 판정 | 이유 (원문) |", "|---|---|---|"]
            for k in CRITERIA:
                c = r["criteria"].get(k, {})
                md.append(f"| {CRITERIA_KO[k]} | {c.get('verdict', '-')} | {esc(c.get('reason', ''))} |")
    return "\n".join(md) + "\n"
