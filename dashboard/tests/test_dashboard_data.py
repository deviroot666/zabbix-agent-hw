import json

import pytest

import dash_data
from dash_testdata import (ACTIVE, FAKE_TOKEN, FINISHED, MALICIOUS, REAL_RUN, REAL_VAR, fixed_now,
                           snapshot)


def src(var, now=None):
    return dash_data.DataSource(var, now=now) if now else dash_data.DataSource(var)


def test_board_in_time_order_skips_broken_lines(var_dir):
    b = src(var_dir).board(FINISHED)
    assert [e["id"] for e in b["events"]] == [1, 2, 3, 4, 5, 6]
    assert b["finished"] and not b["active"] and b["status"] == "완료"
    assert b["verdict"]["result"] == "PASS"
    assert [c["label"] for c in b["verdict"]["criteria"]] == ["정확성", "일관성", "근거성", "완전성", "신속성"]


def test_since_returns_only_new_records(var_dir):
    b = src(var_dir).board(FINISHED, since=4)
    assert [e["id"] for e in b["events"]] == [5, 6]
    assert b["last_id"] == 6


def test_unknown_kinds_and_authors_pass_through(var_dir):
    b = src(var_dir, fixed_now(var_dir, ACTIVE, 10)).board(ACTIVE)
    assert [e["kind"] for e in b["events"]] == ["수정안", "테스트", "검토", "후보 관찰", "교체", "새 종류"]
    assert b["events"][2]["author"] == "review" and b["events"][-1]["result"] == "MAYBE"
    assert b["active"] and b["status"] == "진행 중" and b["verdict"] is None


def test_stale_run_without_verdict_is_not_active(var_dir):
    b = src(var_dir, fixed_now(var_dir, ACTIVE, dash_data.ACTIVE_WINDOW_S + 1)).board(ACTIVE)
    assert not b["active"] and b["status"] == "평가 없음"


def test_criteria_known_first_then_fix_safety_then_unknown(var_dir):
    v = src(var_dir).board(MALICIOUS)["verdict"]
    keys = [c["key"] for c in v["criteria"]]
    assert keys == ["accuracy", "consistency", "evidence", "completeness", "speed", "fix_safety", "custom_x"]
    labels = {c["key"]: c["label"] for c in v["criteria"]}
    assert labels["fix_safety"] == "수정 안전성" and labels["custom_x"] == "custom_x"


def test_everything_is_masked(var_dir):
    b = src(var_dir).board(MALICIOUS)
    blob = json.dumps(b, ensure_ascii=False)
    for secret in (FAKE_TOKEN, "8.8.8.8", "abcdefghijklmnop", "SECRETSECRET", "hunter2"):
        assert secret not in blob
    # text is kept as text (escaping is the renderer's job), not dropped
    assert "<script>alert(1)</script>" in b["events"][0]["content"]


@pytest.mark.parametrize("bad", ["../x", "..\\x", "a/b", "", "x" * 101, "a.b", "a b", "%2e%2e", None, 5])
def test_bad_run_ids_are_rejected(var_dir, bad):
    with pytest.raises(dash_data.DataError):
        src(var_dir).board(bad)


def test_missing_run_and_bad_since(var_dir):
    with pytest.raises(dash_data.NotFound):
        src(var_dir).board("20990101-000000-none-0000")
    with pytest.raises(dash_data.DataError):
        src(var_dir).board(FINISHED, since=-1)


def test_runs_list_newest_first(var_dir):
    r = src(var_dir).runs()
    assert [x["run_id"] for x in r["runs"]] == [ACTIVE, FINISHED, MALICIOUS]
    fin = r["runs"][1]
    assert fin["scenario"] == "config" and fin["verdict"] == "PASS" and fin["rolled_back"] and fin["records"] == 6


def test_runs_list_limit(var_dir):
    r = src(var_dir).runs(limit=1)
    assert len(r["runs"]) == 1 and r["truncated"] and r["total"] == 3


def test_no_board_dir_is_empty_not_error(tmp_path):
    assert src(tmp_path / "nothing").runs() == {"runs": [], "total": 0, "truncated": False}
    assert not (tmp_path / "nothing").exists()  # reading never creates directories


def test_reading_writes_nothing(var_dir):
    before = snapshot(var_dir)
    d = src(var_dir)
    d.runs()
    for rid in (FINISHED, ACTIVE, MALICIOUS):
        d.board(rid)
    assert snapshot(var_dir) == before


def test_cache_picks_up_appended_records(var_dir):
    d = src(var_dir)
    assert d.board(FINISHED)["last_id"] == 6
    with open(var_dir / "board" / f"{FINISHED}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": 7, "ts": "2026-12-15T10:01:00+09:00", "author": "dev", "kind": "수정안",
                            "content": "new", "evidence": [], "result": "제출"}, ensure_ascii=False) + "\n")
    b = d.board(FINISHED, since=6)
    assert [e["id"] for e in b["events"]] == [7]


def test_size_cap_drops_partial_first_line(tmp_path):
    p = tmp_path / "f.jsonl"
    p.write_bytes(b'{"id": 1, "content": "' + b"x" * 100 + b'"}\n{"id": 2}\n')
    assert dash_data.parse_jsonl(dash_data.read_tail_bytes(p, 20)) == [{"id": 2}]


def test_real_run_fixture(tmp_path):
    b = src(REAL_VAR).board(REAL_RUN)
    assert [(e["author"], e["kind"], e["result"]) for e in b["events"]] == [
        ("deploy", "배포", "started"), ("zabbix", "관찰", "FAIL"), ("dev", "진단", None),
        ("orchestrator", "결정", None), ("deploy", "배포", "rolled_back"), ("zabbix", "관찰", "PASS"),
        ("chief", "평가", "FAIL")]
    v = b["verdict"]
    assert [(c["label"], c["verdict"]) for c in v["criteria"]] == [
        ("정확성", "FAIL"), ("일관성", "FAIL"), ("근거성", "FAIL"), ("완전성", "PASS"), ("신속성", "PASS")]
