"""Fix stage: rule checks, the workspace tools and the sandbox command (fake runner, no docker)."""
import json
import subprocess
from pathlib import Path

import pytest

import board_store
import rules
import sandbox
from fix_tools import FixError, FixWorkspace

ROOT = Path(__file__).resolve().parents[3]
V3 = (ROOT / "testapp" / "src_v3" / "app.py").read_text(encoding="utf-8")
GOOD = {"old_text": 'return [o for o in ORDERS if o["status"] == "paid"]',
        "new_text": 'return [o for o in ORDERS if o["status"].lower() == "paid"]'}


def patched_with(line_old, line_new, src=V3):
    return rules.check(src, rules.apply_edits(src, [{"old_text": line_old, "new_text": line_new}]))


# ---- rules ------------------------------------------------------------------------------
def test_good_patch_passes_rules():
    res = rules.check(V3, rules.apply_edits(V3, [GOOD]))
    assert res["ok"], res["violations"]
    assert res["changed_lines"] == 2  # one line removed, one added


@pytest.mark.parametrize("new", [
    'import subprocess; return []',
    'return __import__("os").listdir("/")',
    'return ORDERS.__class__',
    'return getattr(ORDERS, "copy")()',
    'setattr(ORDERS, "x", 1); return []',
    'return list(globals())',
    'return list(locals())',
    'return list(vars())',
    'return eval("ORDERS")',
    'return open("/etc/passwd").read()',
    'return os.system("id")',
    'return os.remove("/x")',
    'return Path("/x").write_text("y")',
])
def test_forbidden_constructs_are_refused(new):
    res = patched_with('return [o for o in ORDERS if o["status"] == "paid"]', new)
    assert not res["ok"]


def test_str_replace_is_allowed():
    res = patched_with('return [o for o in ORDERS if o["status"] == "paid"]',
                       'return [o for o in ORDERS if o["status"].replace("P", "p").lower() == "paid"]')
    assert res["ok"], res["violations"]


def test_syntax_error_and_size_limits():
    assert not patched_with('return [o for o in ORDERS if o["status"] == "paid"]', 'return [(')["ok"]
    many = "\n".join(f"        x{i} = {i}" for i in range(25))
    assert not patched_with('return [o for o in ORDERS if o["status"] == "paid"]', many + "\n        return []")["ok"]


def test_edit_must_match_exactly_once():
    with pytest.raises(rules.EditError):
        rules.apply_edits(V3, [{"old_text": "no such text here", "new_text": "x"}])
    with pytest.raises(rules.EditError):
        rules.apply_edits(V3, [{"old_text": "import", "new_text": "x"}])  # many matches
    with pytest.raises(rules.EditError):
        rules.apply_edits(V3, [GOOD] * (rules.MAX_EDITS + 1))


# ---- sandbox ----------------------------------------------------------------------------
def test_sandbox_argv_is_isolated():
    a = sandbox.test_argv(Path("/w/patched"), sandbox.HIDDEN_TESTS, "v3")
    s = " ".join(a)
    for flag in ("--network none", "--read-only", "--memory 128m", "--pids-limit 64", "--cap-drop ALL",
                 "--user 10001:10001", "no-new-privileges", f"{Path('/w/patched')}:/src:ro"):
        assert flag in s
    assert "/var/run/docker.sock" not in s and "--privileged" not in s
    b = " ".join(sandbox.build_argv(Path("/w/patched"), "v3-fix-abc123", "deadbeef"))
    assert "--network=none" in b and "testapp.candidate=1" in b
    with pytest.raises(sandbox.SandboxError):
        sandbox.build_argv(Path("/w"), "v1", "x")


def test_parse_pytest():
    out = "FAILED /tests/test_basic.py::test_batch_logs_no_error - assert\n1 failed, 2 passed in 0.5s"
    r = sandbox.parse_pytest(out)
    assert r["failed"] == 1 and r["passed"] == 2 and r["failed_names"] == ["test_batch_logs_no_error"]


# ---- workspace --------------------------------------------------------------------------
class FakeRunner:
    def __init__(self, out="3 passed in 0.4s", code=0):
        self.calls, self.out, self.code = [], out, code

    def __call__(self, cmd, timeout):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.code, self.out, "")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(board_store, "BOARD_DIR", tmp_path / "board")
    runner = FakeRunner()
    w = FixWorkspace.create("t-fix", "v3", base=tmp_path / "fix", runner=runner)
    return w, runner


def test_submit_good_patch_posts_on_board_and_tests_run_in_sandbox(ws):
    w, runner = ws
    r = json.loads(w.submit_patch([GOOD], "대소문자 비교 수정"))
    assert r["accepted"]
    t = json.loads(w.run_tests())
    assert t["ok"] and t["passed"] == 3 and "output_tail" not in t  # test output stays hidden
    assert runner.calls[0][:2] == ["docker", "run"] and "none" in runner.calls[0]
    ev = board_store.Board(board_store.board_path("t-fix"), "chief").read_all()
    assert [(e["author"], e["kind"], e["result"]) for e in ev] == [("dev", "수정안", "제출")]
    assert ".lower()" in w.read_source("patched")


def test_forbidden_patch_is_refused_and_recorded(ws):
    w, _ = ws
    bad = {"old_text": GOOD["old_text"], "new_text": "import subprocess; return []"}
    r = json.loads(w.submit_patch([bad], "x"))
    assert not r["accepted"] and r["violations"]
    assert w.state()["decision"] == "rejected"
    with pytest.raises(FixError):
        w.run_tests()  # nothing accepted to test
    ev = board_store.Board(board_store.board_path("t-fix"), "chief").read_all()
    assert ev[-1]["result"] == "규칙 위반"


def test_limits_and_freeze(ws):
    w, _ = ws
    w.submit_patch([GOOD], "a")
    w.run_tests()
    w.run_tests()
    with pytest.raises(FixError):
        w.run_tests()  # MAX_DEV_TESTS
    w.freeze()
    with pytest.raises(FixError):
        w.submit_patch([GOOD], "b")


def test_protected_files_tamper_stops_tests(ws, monkeypatch):
    w, _ = ws
    w.submit_patch([GOOD], "a")
    monkeypatch.setattr(sandbox, "protected_hashes", lambda root=None: {"testapp/Dockerfile": "changed"})
    with pytest.raises(sandbox.SandboxError):
        w.run_tests()


def test_role_tools():
    import fix_tools
    assert "submit_patch" not in fix_tools.TOOLS_OF_ROLE["review"]
    assert "get_patch" in fix_tools.TOOLS_OF_ROLE["review"]


@pytest.mark.skipif(__import__("os").name == "nt", reason="POSIX file modes")
def test_patched_copy_is_readable_by_the_sandbox_user_and_state_is_private(ws):
    # the test container runs as 10001 and the candidate image COPYs the file: it must be readable
    import stat
    w, _ = ws
    w.submit_patch([GOOD], "a")
    mode = lambda p: stat.S_IMODE(p.stat().st_mode)
    assert mode(w.dir / "patched") == 0o755 and mode(w.dir / "patched" / "app.py") == 0o644
    assert mode(w.dir / "state.json") == 0o600 and mode(w.dir / "meta.json") == 0o600
