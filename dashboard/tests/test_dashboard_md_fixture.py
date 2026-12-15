"""The real-run fixture must be exactly what md_to_fixture makes from the committed report."""
import json

import md_to_fixture
from dash_testdata import REAL_MD, REAL_RUN, REAL_VAR


def test_fixture_matches_conversion_of_the_report():
    run_id, events = md_to_fixture.convert(REAL_MD.read_text(encoding="utf-8"))
    assert run_id == REAL_RUN
    lines = (REAL_VAR / "board" / f"{REAL_RUN}.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x) for x in lines] == events


def test_conversion_details():
    _, events = md_to_fixture.convert(REAL_MD.read_text(encoding="utf-8"))
    assert len(events) == 7
    assert events[0]["ts"] == "2026-12-15T12:07:08+09:00"
    assert events[1]["evidence"][0] == "12:08:46 testapp.health.status = 503"
    assert events[2]["result"] is None and events[2]["kind"] == "진단"
    chief = events[6]
    assert chief["result"] == "FAIL" and set(chief["criteria"]) == {
        "accuracy", "consistency", "evidence", "completeness", "speed"}
    assert chief["criteria"]["completeness"]["verdict"] == "PASS"


def test_refuses_to_overwrite(tmp_path):
    out = tmp_path / "v"
    assert md_to_fixture.main([str(REAL_MD), str(out)]) == 0
    assert md_to_fixture.main([str(REAL_MD), str(out)]) == 1
