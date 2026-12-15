import json
import os
import sys

import pytest

import logfiles
from logfiles import LogError, LogRegistry


@pytest.fixture
def reg(tmp_path):
    app = tmp_path / "app.log"
    app.write_text(
        "2026-12-15T10:00:00+09:00 INFO batch ok processed=3\n"
        "2026-12-15T10:00:10+09:00 ERROR batch failed: KeyError 'qty'\n"
        "2026-12-15T10:00:20+09:00 INFO login password=demo123 from 8.8.8.8 via 10.0.0.5\n"
        "2026-12-15T10:00:30+09:00 ERROR config missing ORDERS_BACKEND_URL\n",
        encoding="utf-8")
    (tmp_path / "app.log.1").write_text("2026-12-15T09:00:00+09:00 ERROR old failure\n", encoding="utf-8")
    deploy = tmp_path / "deploy_history.jsonl"
    deploy.write_text('{"action": "deploy", "to": "v2"}\n', encoding="utf-8")
    return LogRegistry({
        "testapp": ("app", [app, tmp_path / "app.log.1"]),
        "deploy": ("deploy", [deploy]),
        "missing": ("not created yet", [tmp_path / "none.log"]),
    })


def test_list_logs(reg):
    out = json.loads(reg.list_logs())
    names = [e["name"] for e in out["logs"]]
    assert names == ["deploy", "missing", "testapp"]
    testapp = [e for e in out["logs"] if e["name"] == "testapp"][0]
    assert testapp["files"][0]["exists"] and testapp["files"][1]["rotated"]


@pytest.mark.parametrize("bad", ["../etc/passwd", "/etc/passwd", "auth", "TESTAPP", ""])
def test_unknown_names_and_paths_rejected(reg, bad):
    with pytest.raises(LogError, match="unknown log"):
        reg.tail_log(bad)


def test_tail_masks_and_clamps(reg):
    out = json.loads(reg.tail_log("testapp", lines=10_000))
    assert out["requested"] == 500 and out["count"] == 4
    joined = "\n".join(out["lines"])
    assert "demo123" not in joined and "8.8.8.8" not in joined and "10.0.0.5" in joined


def test_search_plain_text_level_and_rotation(reg):
    out = json.loads(reg.search_log("testapp", "failed", level="error"))
    assert out["match_count"] == 1 and "KeyError" in out["matches"][0]["line"]
    out = json.loads(reg.search_log("testapp", "error", level="ERROR", include_rotated=True))
    assert out["files"] == ["app.log.1", "app.log"] and out["match_count"] == 3
    assert out["matches"][0]["file"] == "app.log.1"  # oldest first


def test_search_query_is_not_regex(reg):
    out = json.loads(reg.search_log("testapp", ".*"))
    assert out["match_count"] == 0


def test_search_limits(reg):
    with pytest.raises(LogError, match="1..100"):
        reg.search_log("testapp", "x" * 101)
    with pytest.raises(LogError, match="level"):
        reg.search_log("testapp", "x", level="DEBUGX")
    out = json.loads(reg.search_log("testapp", "2026", max_matches=1))
    assert out["returned"] == 1 and out["truncated"] is True and out["match_count"] == 4
    assert "ORDERS_BACKEND_URL" in out["matches"][0]["line"]  # most recent kept


def test_missing_file(reg):
    with pytest.raises(LogError, match="no file yet"):
        reg.tail_log("missing")


def test_deploy_history_readable(reg):
    out = json.loads(reg.tail_log("deploy"))
    assert '"to": "v2"' in out["lines"][0]


def test_long_line_clipped(tmp_path):
    f = tmp_path / "x.log"
    f.write_text("y" * 5000 + "\n", encoding="utf-8")
    r = LogRegistry({"x": ("x", [f])})
    line = json.loads(r.tail_log("x"))["lines"][0]
    assert len(line) < 2100 and line.endswith("[cut]")


def test_only_end_of_big_file_is_scanned(tmp_path, monkeypatch):
    monkeypatch.setattr(logfiles, "MAX_SCAN_BYTES", 100)
    f = tmp_path / "big.log"
    f.write_text("".join(f"line {i:04d} padding\n" for i in range(100)), encoding="utf-8")
    r = LogRegistry({"big": ("big", [f])})
    out = json.loads(r.search_log("big", "line 0000"))
    assert out["match_count"] == 0 and out["scanned_bytes"] == 100


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlink_rejected(tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("x\n", encoding="utf-8")
    link = tmp_path / "link.log"
    os.symlink(target, link)
    r = LogRegistry({"l": ("l", [link])})
    with pytest.raises(LogError, match="link"):
        r.tail_log("l")
