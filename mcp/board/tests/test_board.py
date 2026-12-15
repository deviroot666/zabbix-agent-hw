import pytest

from board_store import Board, BoardError, board_path

OK = {"verdict": "PASS", "reason": "근거 있음"}


@pytest.fixture
def mk(tmp_path):
    path = tmp_path / "run1.jsonl"
    return lambda role: Board(path, role, base_dir=tmp_path)


def criteria(**over):
    c = {k: dict(OK) for k in ("accuracy", "consistency", "evidence", "completeness", "speed")}
    c.update(over)
    return c


def test_author_is_role_and_ids_increase(mk):
    rec = mk("deploy").post_event("배포", "v1 → v2 배포 시작", ["ts=10:50:44"], "started")
    assert rec["author"] == "deploy" and rec["id"] == 1
    rec2 = mk("zabbix").post_event("관찰", "health 503", ["10:51:46 503"], "FAIL")
    assert rec2["id"] == 2 and rec2["author"] == "zabbix"


@pytest.mark.parametrize("role, kind", [("deploy", "관찰"), ("zabbix", "진단"), ("dev", "배포"),
                                        ("dev", "결정"), ("zabbix", "평가")])
def test_role_may_post_only_its_kind(mk, role, kind):
    with pytest.raises(BoardError, match="may post only"):
        mk(role).post_event(kind, "x")


def test_chief_cannot_post_events(mk):
    with pytest.raises(BoardError, match="cannot post"):
        mk("chief").post_event("평가", "x")


def test_result_values_checked(mk):
    with pytest.raises(BoardError, match="result"):
        mk("zabbix").post_event("관찰", "x", result="OK")
    with pytest.raises(BoardError, match="result"):
        mk("dev").post_event("진단", "x", result="PASS")


def test_completed_requires_pass_after_latest_start(mk):
    d, z = mk("deploy"), mk("zabbix")
    with pytest.raises(BoardError, match="started"):
        d.post_event("배포", "완료", result="completed")
    d.post_event("배포", "시작", result="started")
    z.post_event("관찰", "실패", result="FAIL")
    with pytest.raises(BoardError, match="D2"):
        d.post_event("배포", "완료", result="completed")
    z.post_event("관찰", "정상", result="PASS")
    d.post_event("배포", "다시 시작", result="started")  # PASS was for the earlier start
    with pytest.raises(BoardError, match="D2"):
        d.post_event("배포", "완료", result="completed")
    z.post_event("관찰", "정상", result="PASS")
    assert d.post_event("배포", "완료", result="completed")["result"] == "completed"


def test_masking_and_caps(mk):
    rec = mk("dev").post_event("진단", "password=demo123 from 8.8.8.8 " + "x" * 3000,
                               ["token=abcdef12"] * 20)
    assert "demo123" not in rec["content"] and "8.8.8.8" not in rec["content"]
    assert rec["content"].endswith("[cut]") and len(rec["evidence"]) == 10
    assert "abcdef12" not in rec["evidence"][0]


def test_get_events_filters(mk):
    mk("deploy").post_event("배포", "a", result="started")
    mk("zabbix").post_event("관찰", "b", result="PASS")
    mk("orchestrator").post_event("결정", "c")
    g = mk("chief").get_events(since_id=1)
    assert [e["id"] for e in g["events"]] == [2, 3]
    assert mk("dev").get_events(kind="관찰")["events"][0]["content"] == "b"
    assert mk("dev").get_events(limit=1)["truncated"] is True


def test_verdict_chief_only_once_and_consistent(mk):
    with pytest.raises(BoardError, match="only the chief"):
        mk("dev").write_verdict("PASS", criteria(), "s")
    chief = mk("chief")
    with pytest.raises(BoardError, match="exactly"):
        chief.write_verdict("PASS", {"accuracy": OK}, "s")
    with pytest.raises(BoardError, match="reason"):
        chief.write_verdict("PASS", criteria(speed={"verdict": "PASS", "reason": " "}), "s")
    with pytest.raises(BoardError, match="worst"):
        chief.write_verdict("PASS", criteria(accuracy={"verdict": "FAIL", "reason": "틀림"}), "s")
    rec = chief.write_verdict("WARN", criteria(speed={"verdict": "WARN", "reason": "느림"}), "요약")
    assert rec["kind"] == "평가" and rec["result"] == "WARN" and rec["criteria"]["speed"]["verdict"] == "WARN"
    with pytest.raises(BoardError, match="already"):
        chief.write_verdict("PASS", criteria(), "s")


def test_board_file_location_enforced(tmp_path):
    with pytest.raises(BoardError):
        Board(tmp_path / "sub" / "x.jsonl", "dev", base_dir=tmp_path)
    with pytest.raises(BoardError):
        Board(tmp_path / "x.txt", "dev", base_dir=tmp_path)
    with pytest.raises(BoardError):
        Board(tmp_path / "x.jsonl", "admin", base_dir=tmp_path)
    for bad in ("", "../x", "a/b", "a b"):
        with pytest.raises(BoardError):
            board_path(bad)


@pytest.mark.parametrize("empty", ["", " ", "none", "None", "null"])
def test_empty_result_for_kinds_without_result(mk, empty):
    assert mk("dev").post_event("진단", "원인", result=empty)["result"] is None
    assert mk("orchestrator").post_event("결정", "롤백", result=empty)["result"] is None


def test_empty_result_still_rejected_where_a_result_is_required(mk):
    with pytest.raises(BoardError, match="result"):
        mk("zabbix").post_event("관찰", "x", result="")
