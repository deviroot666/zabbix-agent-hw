"""Korean author labels, the dry-run banner and JSON-escaped quotes (display only)."""
import dash_data
import dash_export
from dash_testdata import CRIT5, ev, write_jsonl

DRY = "20261215-130000-config-dddd"
REAL = "20261215-140000-fix-code-eeee"


def make(tmp_path):
    v = tmp_path / "var"
    write_jsonl(v / "board" / f"{DRY}.jsonl", [
        ev(1, "deploy", "배포", "[dry-run] v1 → v2 배포", "started"),
        ev(2, "chief", "평가", "[dry-run] 흐름 시험", "PASS", criteria=CRIT5)])
    write_jsonl(v / "board" / f"{REAL}.jsonl", [
        ev(1, "deploy", "배포", "v1 → v3 배포", "started"),
        ev(2, "zabbix", "관찰", "FAIL", "FAIL"), ev(3, "dev", "수정안", "x", "제출"),
        ev(4, "review", "검토", "y", "승인"), ev(5, "orchestrator", "결정", "z"),
        ev(6, "newrole", "관찰", "w"),
        ev(7, "chief", "평가", '최소 수정(\\"PAID\\")을 교체했다', "PASS",
           criteria={**CRIT5, "accuracy": {"verdict": "PASS", "reason": '비교값 \\"PAID\\"'}})])
    return dash_data.DataSource(v)


def test_author_labels_in_korean_and_unknown_kept(tmp_path):
    b = make(tmp_path).board(REAL)
    assert [e["author_label"] for e in b["events"]] == ["배포", "Zabbix", "개발", "검토", "진행", "newrole", "총괄"]
    assert [e["author"] for e in b["events"]][:2] == ["deploy", "zabbix"]  # raw value kept


def test_dry_run_flag(tmp_path):
    d = make(tmp_path)
    assert d.board(DRY)["dry_run"] and d.run_summary(DRY)["dry_run"]
    assert not d.board(REAL)["dry_run"] and not d.run_summary(REAL)["dry_run"]


def test_escaped_quotes_shown_plain(tmp_path):
    b = make(tmp_path).board(REAL)
    v = b["verdict"]
    assert v["content"] == '최소 수정("PAID")을 교체했다'
    assert v["criteria"][0]["reason"] == '비교값 "PAID"'


def test_export_banner_and_labels(tmp_path):
    d = make(tmp_path)
    dry = dash_export.render_run_html(d, DRY, generated_at="T")
    real = dash_export.render_run_html(d, REAL, generated_at="T")
    assert "모의 실행 (LLM 호출 없음)" in dry and "모의 실행" not in real
    assert "<td>총괄</td>" in real and "<td>chief</td>" not in real
    assert '\\&quot;' not in real and "\\\"" not in real
