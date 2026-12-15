import base64
import hashlib
import re

import pytest

import dash_data
import dash_export
from dash_testdata import ACTIVE, FINISHED, MALICIOUS, REAL_RUN, REAL_VAR, fixed_now


def render(var, run_id, **kw):
    return dash_export.render_run_html(dash_data.DataSource(var, **kw), run_id, generated_at="T")


def test_self_contained(var_dir):
    page = render(var_dir, FINISHED)
    low = page.lower()
    for bad in ("<script", "http://", "https://", "src=", "<link", "@import", "url("):
        assert bad not in low, bad
    assert page.count("<style>") == 1


def test_csp_hash_matches_style(var_dir):
    page = render(var_dir, FINISHED)
    style = re.search(r"<style>(.*?)</style>", page, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(style.encode("utf-8")).digest()).decode()
    assert f"style-src 'sha256-{digest}'" in page
    assert "default-src 'none'" in page and "script-src 'none'" in page


def test_agent_text_is_escaped_and_masked(var_dir):
    page = render(var_dir, MALICIOUS)
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<img src=x" not in page and "&lt;img src=x onerror=alert(2)&gt;" in page
    assert "<b>bold</b>" not in page
    assert "hunter2" not in page and "8.8.8.8" not in page
    assert "수정 안전성" in page and "custom_x" in page


def test_in_progress_run_is_refused(var_dir):
    with pytest.raises(dash_export.NotFinished):
        render(var_dir, ACTIVE, now=fixed_now(var_dir, ACTIVE, 10))


def test_bad_run_id(var_dir):
    with pytest.raises(dash_data.DataError):
        render(var_dir, "../x")


def test_real_run_export_contains_board_and_verdict():
    page = render(REAL_VAR, REAL_RUN)
    assert "ORDERS_BACKEND_URL" in page            # chief's reason quotes the real log line
    assert "원인 분류: 자원" in page                  # the (deliberately wrong) diagnosis, as recorded
    assert page.count("<tr><td>") >= 7 + 5          # 7 board records + 5 criteria
    assert "정확성" in page and "신속성" in page


def test_cli_writes_only_the_given_file(var_dir, tmp_path):
    out = tmp_path / "out" / "x.html"
    assert dash_export.main([FINISHED, "-o", str(out), "--data-root", str(var_dir)]) == 0
    assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    assert dash_export.main(["../x", "-o", str(out), "--data-root", str(var_dir)]) == 1
