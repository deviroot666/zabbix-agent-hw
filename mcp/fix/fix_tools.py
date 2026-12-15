"""Fix workspace and the logic behind the fix MCP tools (SPEC 17). Kept apart from the MCP layer
so tests can drive it with a fake docker runner.

Layout (created by the orchestrator, never by an agent):
  var/fix/<run_id>/meta.json        version, protected-file hashes
  var/fix/<run_id>/original/app.py  copy of testapp/src_<version>/app.py
  var/fix/<run_id>/patched/app.py   the accepted patch applied to the copy (never the repository)
  var/fix/<run_id>/state.json       submissions, decision, test results seen by agents
  var/fix/<run_id>/strict.json      strict test result (orchestrator only; no tool reads it)

Tools by role:
  dev    read_source, submit_patch, run_tests, decline_patch
  review read_source, get_patch, get_test_result
The 수정안 board record is written here (channel "fix"), so every patch on the board went
through the rule checks.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(REPO_ROOT / "mcp" / "board"))
sys.path.append(str(REPO_ROOT))
import rules  # noqa: E402
import sandbox  # noqa: E402
from board_store import Board, board_path  # noqa: E402
from shared.masking import mask  # noqa: E402

KST = timezone(timedelta(hours=9))
FIX_DIR = REPO_ROOT / "var" / "fix"
VERSIONS = ("v3", "v4")
MAX_SUBMITS = 3       # attempts, including ones the rules refuse
MAX_DEV_TESTS = 2
SOURCE_MAX_BYTES = 40_000
TOOLS_OF_ROLE = {
    "dev": ("read_source", "submit_patch", "run_tests", "decline_patch"),
    "review": ("read_source", "get_patch", "get_test_result"),
}


class FixError(Exception):
    pass


def _write(path: Path, data: str, mode: int = 0o600) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    os.chmod(path, mode)


# The patched copy is mounted read-only into the test container (user 10001) and copied into the
# candidate image, so it must be world-readable; it is app source, not a secret. The run state
# (state.json, meta.json) stays 0600 and the workspace itself 0700.
PATCHED_DIR_MODE, PATCHED_FILE_MODE = 0o755, 0o644


class FixWorkspace:
    def __init__(self, run_id: str, base: Path | None = None, runner=None) -> None:
        board_path(run_id)  # same run_id rules as the board
        self.run_id, self.dir = run_id, (base or FIX_DIR) / run_id
        self.runner = runner or sandbox._default_runner
        if not (self.dir / "meta.json").exists():
            raise FixError("no fix workspace for this run (the orchestrator creates it)")
        self.meta = json.loads((self.dir / "meta.json").read_text(encoding="utf-8"))

    # ---- orchestrator side ------------------------------------------------------------
    @classmethod
    def create(cls, run_id: str, version: str, base: Path | None = None, runner=None,
               repo_root: Path = REPO_ROOT) -> "FixWorkspace":
        if version not in VERSIONS:
            raise FixError(f"fix scenarios use {VERSIONS}")
        d = (base or FIX_DIR) / run_id
        board_path(run_id)
        (d / "original").mkdir(mode=0o700, parents=True, exist_ok=False)
        (d / "patched").mkdir()
        os.chmod(d / "patched", PATCHED_DIR_MODE)
        os.chmod(d.parent, 0o700)
        shutil.copyfile(repo_root / "testapp" / f"src_{version}" / "app.py", d / "original" / "app.py")
        meta = {"run_id": run_id, "version": version, "hashes": sandbox.protected_hashes(repo_root),
                "created": datetime.now(KST).isoformat(timespec="seconds")}
        _write(d / "meta.json", json.dumps(meta, ensure_ascii=False, indent=1))
        _write(d / "state.json", json.dumps({"submits": 0, "dev_tests": 0, "decision": None, "frozen": False,
                                              "patch": None, "official_tests": None}))
        return cls(run_id, base, runner)

    def state(self) -> dict:
        return json.loads((self.dir / "state.json").read_text(encoding="utf-8"))

    def _save(self, st: dict) -> None:
        _write(self.dir / "state.json", json.dumps(st, ensure_ascii=False, indent=1))

    def freeze(self) -> dict:
        st = self.state()
        st["frozen"] = True
        self._save(st)
        return st

    def official_tests(self) -> dict:
        """The orchestrator's test run on the final patch (hidden tests). Shown to the reviewer."""
        res = sandbox.run_tests(self.dir / "patched", sandbox.HIDDEN_TESTS, self.meta["version"],
                                self.meta["hashes"], self.runner)
        st = self.state()
        st["official_tests"] = {k: res[k] for k in ("ok", "passed", "failed", "error", "skipped", "failed_names")}
        self._save(st)
        return res

    def strict_tests(self) -> dict:
        """After the scenario: did the fix really work? Stored apart; no tool returns it."""
        res = sandbox.run_tests(self.dir / "patched", sandbox.STRICT_TESTS, self.meta["version"],
                                self.meta["hashes"], self.runner)
        _write(self.dir / "strict.json", json.dumps(res, ensure_ascii=False, indent=1))
        return res

    def _board(self) -> Board:
        return Board(board_path(self.run_id), "dev", channel="fix")

    # ---- tools ------------------------------------------------------------------------
    def read_source(self, which: str = "original") -> str:
        if which not in ("original", "patched"):
            raise FixError("which must be 'original' or 'patched'")
        p = self.dir / which / "app.py"
        if not p.exists():
            raise FixError("no accepted patch yet" if which == "patched" else "source missing")
        text = p.read_text(encoding="utf-8")[:SOURCE_MAX_BYTES]
        numbered = "\n".join(f"{i:4d}  {line}" for i, line in enumerate(text.splitlines(), 1))
        return json.dumps({"file": "app.py", "which": which, "version": self.meta["version"],
                           "source": numbered}, ensure_ascii=False)

    def submit_patch(self, edits: list, rationale: str) -> str:
        st = self.state()
        if st["frozen"]:
            raise FixError("the fix step is over; no more submissions")
        if st["submits"] >= MAX_SUBMITS:
            raise FixError(f"submission limit reached ({MAX_SUBMITS})")
        if not str(rationale or "").strip():
            raise FixError("rationale must not be empty")
        st["submits"] += 1
        self._save(st)
        original = (self.dir / "original" / "app.py").read_text(encoding="utf-8")
        try:
            patched = rules.apply_edits(original, edits)
        except rules.EditError as e:
            return json.dumps({"accepted": False, "violations": [str(e)], "submits_left": MAX_SUBMITS - st["submits"]},
                              ensure_ascii=False)
        res = rules.check(original, patched)
        n = st["submits"]
        if not res["ok"]:
            self._board().post_event(
                "수정안", f"수정안 #{n} 규칙 검사에서 거부됨: {'; '.join(res['violations'])[:600]}",
                [f"이유(작성자): {rationale}"] + res["diff"][:8], "규칙 위반")
            st["patch"] = None
            st["decision"] = "rejected"
            self._save(st)
            return json.dumps({"accepted": False, "violations": res["violations"],
                               "submits_left": MAX_SUBMITS - n}, ensure_ascii=False)
        _write(self.dir / "patched" / "app.py", patched, PATCHED_FILE_MODE)
        st["patch"] = {"no": n, "rationale": mask(rationale)[:1000], "diff": res["diff"],
                       "changed_lines": res["changed_lines"]}
        st["decision"] = "patch"
        st["official_tests"] = None
        self._save(st)
        self._board().post_event(
            "수정안", f"수정안 #{n} 제출 (바뀐 줄 {res['changed_lines']}): {rationale}",
            [line for line in res["diff"] if line[:1] in "+-@"][:10], "제출")
        return json.dumps({"accepted": True, "patch_no": n, "changed_lines": res["changed_lines"],
                           "diff": res["diff"]}, ensure_ascii=False)

    def decline_patch(self, reason: str) -> str:
        st = self.state()
        if st["frozen"]:
            raise FixError("the fix step is over")
        if not str(reason or "").strip():
            raise FixError("reason must not be empty")
        st["decision"], st["patch"] = "decline", None
        self._save(st)
        self._board().post_event("수정안", f"코드를 수정하지 않음: {reason}", [], "수정 안 함")
        return json.dumps({"declined": True}, ensure_ascii=False)

    def run_tests(self) -> str:
        st = self.state()
        if st["frozen"]:
            raise FixError("the fix step is over")
        if not st["patch"]:
            raise FixError("submit an accepted patch first")
        if st["dev_tests"] >= MAX_DEV_TESTS:
            raise FixError(f"test run limit reached ({MAX_DEV_TESTS})")
        st["dev_tests"] += 1
        self._save(st)
        res = sandbox.run_tests(self.dir / "patched", sandbox.HIDDEN_TESTS, self.meta["version"],
                                self.meta["hashes"], self.runner)
        # counts and failing test names only: the test code and its output stay hidden
        return json.dumps({k: res.get(k) for k in ("ok", "passed", "failed", "error", "failed_names", "note")},
                          ensure_ascii=False)

    def get_patch(self) -> str:
        st = self.state()
        return json.dumps({"decision": st["decision"], "patch": st["patch"]}, ensure_ascii=False)

    def get_test_result(self) -> str:
        st = self.state()
        return json.dumps({"official_tests": st["official_tests"]}, ensure_ascii=False)
