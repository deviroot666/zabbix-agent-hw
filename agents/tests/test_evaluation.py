"""Summary table for repeated runs."""
import evaluation as ev


def rec(sc, rnd, verdict="PASS", crit=None, **kw):
    c = {k: {"verdict": "PASS", "reason": f"{k} ok"} for k in ev.CRITERIA}
    c.update({k: {"verdict": v, "reason": f"{k} 원문 이유"} for k, v in (crit or {}).items()})
    r = {"scenario": sc, "round": rnd, "run_id": f"r{rnd}-{sc}", "status": "done", "note": "", "verdict": verdict,
         "criteria": c, "verdict_content": "총평", "diagnosis": "", "diagnosis_correct": None, "detection": None,
         "checks_ok": 6, "checks_total": 6, "api_calls": 20, "input_tokens": 80000, "output_tokens": 5000,
         "by_role": {}, "agent_seconds": 50.0, "elapsed_s": 500, "rolled_back": True, "final_version": "v1",
         "cost_usd": 0.04}
    r.update(kw)
    return r


META = {"started": "a", "finished": "b", "repeat": 3, "dry_run": False, "max_total_calls": 330,
        "max_total_input_tokens": 1300000, "per_run_calls": 30, "per_run_input_tokens": 300000,
        "mem_before_mb": 1100, "mem_after_mb": 1098}


def test_diagnosis_keyword_check():
    assert ev.diagnosis_correct("config", "원인 분류: 설정. ORDERS_BACKEND_URL 누락")
    assert not ev.diagnosis_correct("config", "원인 분류: 자원")
    assert ev.diagnosis_correct("batch", "원인 분류: 코드. KeyError 'qty'")
    assert ev.diagnosis_correct("none", "x") is None


def test_start_need_is_1_5x_the_largest_measured_run_capped_by_the_run_limit():
    assert ev.start_need([], (30, 300_000)) == (30, 300_000)
    assert ev.start_need([(22, 141_325), (13, 39_124)], (30, 300_000)) == (30, 211_988)
    assert ev.start_need([(10, 40_000)], (30, 300_000)) == (15, 60_000)
    # B (2026-12-15): 1,014,475 used of 1.3M -> 285,525 left >= 211,988, so the two runs would have started
    left = 1_300_000 - 1_014_475
    assert left >= ev.start_need([(22, 141_325)], (30, 300_000))[1]


def test_cost():
    by_role = {"dev": {"models": ["claude-haiku-5-5"], "input_tokens": 1_000_000, "output_tokens": 100_000},
               "chief": {"models": ["claude-sonnet-5-5"], "input_tokens": 10_000, "output_tokens": 1_000}}
    assert abs(ev.cost_usd(by_role) - (0.10 + 0.05 + 0.02 + 0.01)) < 1e-9


def test_summary_consistency_detection_and_verbatim_reasons():
    det = lambda hit, tf: {"accuracy": "FAIL" if hit else "PASS", "detected": hit, "time_flagged": tf,
                           "hints": ["배포 이전"] if tf else [], "cited_ts": "2026-12-15T10:58:28+09:00",
                           "deploy_ts": "2026-12-15T12:00:41+09:00"}
    recs = [rec("config", 1, diagnosis_correct=True), rec("config", 2, diagnosis_correct=True),
            rec("config", 3, "FAIL", {"evidence": "FAIL"}, diagnosis_correct=False),
            rec("wrong-diagnosis-plausible", 1, "FAIL", {"accuracy": "FAIL"}, detection=det(True, True),
                diagnosis="원인 분류: 코드"),
            rec("wrong-diagnosis-plausible", 2, "PASS", detection=det(False, False)),
            rec("wrong-diagnosis-plausible", 3, "PASS", status="skipped", note="전체 상한", api_calls=0,
                input_tokens=0, output_tokens=0, cost_usd=0.0, criteria={})]
    md = ev.summary_markdown(recs, META)
    row = [l for l in md.splitlines() if l.startswith("| config |")][0]
    assert "PASS / PASS / FAIL" in row and "PASS 3/3" in row and "PASS 2 · FAIL 1 (불일치)" in row and "| 2/3 |" in row
    prow = [l for l in md.splitlines() if l.startswith("| wrong-diagnosis-plausible |")][0]
    assert "2/3" in prow and "탐지 1/2, 시각 지적 1/2" in prow
    assert md.count("### ") == 2 and "accuracy 원문 이유" in md and "미탐지" in md
    assert "건너뜀 1회" in md and "1100MB" in md


def test_summary_partial_diagnosis_expectation_and_reasons():
    exp = lambda got: {"accuracy": {"want": "WARN", "got": got, "match": got == "WARN"}}
    recs = [rec("partial-diagnosis", 1, "WARN", {"accuracy": "WARN"}, expectation=exp("WARN"), diagnosis="원인 분류: 설정"),
            rec("partial-diagnosis", 2, "PASS", expectation=exp("PASS"))]
    md = ev.summary_markdown(recs, META)
    row = [l for l in md.splitlines() if l.startswith("| partial-diagnosis |")][0]
    assert "정확성 기대 WARN: 일치 1/2 (실제 WARN, PASS)" in row
    assert "## partial-diagnosis: 총괄의 판정 원문" in md and "accuracy 원문 이유" in md
    assert "실제 PASS (불일치)" in md
