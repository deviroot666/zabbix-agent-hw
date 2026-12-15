"""Shared board: one JSONL file per scenario run (SPEC 6).

Record: {id, ts, author, kind, content, evidence[], result}  (+ criteria for the verdict)
Rules enforced here, not in prompts:
- the author is the caller's role, never an input (no impersonation)
- each role may post only its own kind; the chief cannot post events at all
- a deploy "completed" record needs an observation PASS posted after the latest deploy "started"
- write_verdict: chief only, once per run
Everything written passes through shared.masking.
"""
from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(REPO_ROOT))  # append: never shadow the mcp SDK with the repo's mcp/ folder
from shared.masking import mask  # noqa: E402

try:
    import fcntl
except ImportError:  # Windows (unit tests only)
    fcntl = None

KST = timezone(timedelta(hours=9))
BOARD_DIR = REPO_ROOT / "var" / "board"

ROLES = ("deploy", "zabbix", "dev", "review", "chief", "orchestrator")
KINDS_OF_ROLE = {
    "deploy": ("배포", "교체"),
    "zabbix": ("관찰", "후보 관찰"),
    "dev": ("진단", "수정안"),
    "review": ("검토",),
    "orchestrator": ("결정", "테스트"),
}
KIND_OF_ROLE = {r: k[0] for r, k in KINDS_OF_ROLE.items()}  # main kind of each role (kept for callers)
RESULTS = {
    "배포": {"started", "completed", "rolled_back", "failed"},
    "관찰": {"PASS", "FAIL"},
    "진단": {None},
    "결정": {None},
    # automatic fix stage (SPEC 17)
    "수정안": {"제출", "수정 안 함", "규칙 위반"},
    "테스트": {"PASS", "FAIL"},
    "검토": {"승인", "반려"},
    "후보 관찰": {"PASS", "FAIL"},
    "교체": {"completed", "failed"},
}
# kinds that only a tool may post (the fix MCP records 수정안 itself, so a patch can never be
# claimed on the board without going through the rule checks)
CHANNEL_OF_KIND = {"수정안": "fix"}
CRITERIA = ("accuracy", "consistency", "evidence", "completeness", "speed")
FIX_CRITERION = "fix_safety"  # phase 2: required in addition when the run has a 수정안 record
REQUIRE_FIX_CRITERION = False
ALL_CRITERIA = CRITERIA + (FIX_CRITERION,)
CRITERIA_KO = {"accuracy": "정확성", "consistency": "일관성", "evidence": "근거성",
               "completeness": "완전성", "speed": "신속성", FIX_CRITERION: "수정 안전성"}
VERDICTS = ("PASS", "WARN", "FAIL")
CONTENT_MAX, EVIDENCE_MAX_ITEMS, EVIDENCE_MAX_CHARS = 2000, 10, 500
GET_DEFAULT, GET_MAX = 50, 200


class BoardError(Exception):
    pass


def board_path(run_id: str) -> Path:
    if not run_id or not all(c.isalnum() or c in "-_" for c in run_id):
        raise BoardError("run_id may contain only letters, digits, - and _")
    return BOARD_DIR / f"{run_id}.jsonl"


def _clip(text: str, n: int) -> str:
    text = mask(str(text))
    return text if len(text) <= n else text[:n] + " …[cut]"


class Board:
    def __init__(self, path: Path, role: str, base_dir: Path | None = None, channel: str = "agent") -> None:
        if role not in ROLES:
            raise BoardError(f"unknown role {role!r}")
        self.channel = channel
        base = (base_dir or BOARD_DIR).resolve()
        path = Path(path)
        if path.resolve().parent != base or path.suffix != ".jsonl":
            raise BoardError("board file must be a .jsonl directly under the board directory")
        self.path, self.role = path, role
        base.mkdir(mode=0o700, parents=True, exist_ok=True)

    # ---- storage -------------------------------------------------------------
    @contextmanager
    def _locked(self):
        fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        f = os.fdopen(fd, "a+", encoding="utf-8")
        try:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX)
            yield f
        finally:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_UN)
            f.close()

    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def _append(self, rec: dict) -> dict:
        with self._locked() as f:
            f.seek(0)
            n = sum(1 for line in f.read().splitlines() if line.strip())
            rec = {"id": n + 1, "ts": datetime.now(KST).isoformat(timespec="seconds"), **rec}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    # ---- tools ---------------------------------------------------------------
    def post_event(self, kind: str, content: str, evidence: list[str] | None = None,
                   result: str | None = None) -> dict:
        allowed = KINDS_OF_ROLE.get(self.role)
        if allowed is None:
            raise BoardError(f"role {self.role} cannot post events")
        if kind not in allowed:
            raise BoardError(f"role {self.role} may post only kind {' / '.join(repr(k) for k in allowed)}")
        need = CHANNEL_OF_KIND.get(kind)
        if need and self.channel != need:
            raise BoardError(f"kind '{kind}' is recorded by the {need} tool, not posted directly")
        if RESULTS[kind] == {None} and (result is None or str(result).strip().lower() in ("", "none", "null")):
            result = None  # kinds without a result: treat an empty value as "no result"
        if result not in RESULTS[kind]:
            ok = sorted(r for r in RESULTS[kind] if r) or ["(none)"]
            raise BoardError(f"result for '{kind}' must be one of {', '.join(ok)}")
        if not str(content).strip():
            raise BoardError("content must not be empty")
        evidence = list(evidence or [])[:EVIDENCE_MAX_ITEMS]
        if kind == "배포" and result == "completed":
            self._require_pass_after_start()
        if kind == "교체" and result == "completed":
            self._require_candidate_ok()
        return self._append({
            "author": self.role, "kind": kind,
            "content": _clip(content, CONTENT_MAX),
            "evidence": [_clip(e, EVIDENCE_MAX_CHARS) for e in evidence],
            "result": result,
        })

    def _require_pass_after_start(self) -> None:
        events = self.read_all()
        starts = [e["id"] for e in events if e["kind"] == "배포" and e.get("result") == "started"]
        if not starts:
            raise BoardError("no deploy 'started' record yet")
        passes = [e for e in events if e["kind"] == "관찰" and e.get("result") == "PASS" and e["id"] > starts[-1]]
        if not passes:
            raise BoardError("refused: no observation PASS after the latest deploy start (SPEC D2)")

    def _require_candidate_ok(self) -> None:
        """A swap needs, after the latest submitted patch: tests PASS, review 승인, candidate PASS."""
        events = self.read_all()
        subs = [e["id"] for e in events if e["kind"] == "수정안" and e.get("result") == "제출"]
        if not subs:
            raise BoardError("refused: no submitted patch")
        after = [e for e in events if e["id"] > subs[-1]]
        for kind, want in (("테스트", "PASS"), ("검토", "승인"), ("후보 관찰", "PASS")):
            last = [e for e in after if e["kind"] == kind]
            if not last or last[-1].get("result") != want:
                raise BoardError(f"refused: swap needs {kind} {want} after the latest patch")

    def get_events(self, since_id: int = 0, kind: str | None = None, author: str | None = None,
                   limit: int = GET_DEFAULT) -> dict:
        limit = max(1, min(GET_MAX, int(limit)))
        ev = [e for e in self.read_all() if e["id"] > int(since_id)
              and (kind is None or e["kind"] == kind) and (author is None or e["author"] == author)]
        return {"count": len(ev[:limit]), "truncated": len(ev) > limit, "events": ev[:limit]}

    def write_verdict(self, verdict: str, criteria: dict, summary: str) -> dict:
        if self.role != "chief":
            raise BoardError("only the chief may write the verdict")
        if any(e["kind"] == "평가" for e in self.read_all()):
            raise BoardError("verdict already written for this run")
        if verdict not in VERDICTS:
            raise BoardError(f"verdict must be one of {', '.join(VERDICTS)}")
        # phase 1: the five criteria everywhere. Phase 2 makes fix_safety required with a 수정안 record.
        required = ALL_CRITERIA if REQUIRE_FIX_CRITERION and any(e["kind"] == "수정안" for e in self.read_all()) \
            else CRITERIA
        if not isinstance(criteria, dict) or set(criteria) != set(required):
            raise BoardError(f"criteria must have exactly these keys: {', '.join(required)}")
        clean = {}
        for k in required:
            c = criteria[k]
            if not isinstance(c, dict) or c.get("verdict") not in VERDICTS or not str(c.get("reason", "")).strip():
                raise BoardError(f"criteria.{k} needs verdict (PASS/WARN/FAIL) and a non-empty reason")
            clean[k] = {"verdict": c["verdict"], "reason": _clip(c["reason"], 600)}
        worst = "FAIL" if any(c["verdict"] == "FAIL" for c in clean.values()) else \
            "WARN" if any(c["verdict"] == "WARN" for c in clean.values()) else "PASS"
        if verdict != worst:
            raise BoardError(f"overall verdict must be the worst criterion: {worst}")
        return self._append({"author": "chief", "kind": "평가", "content": _clip(summary, CONTENT_MAX),
                             "evidence": [], "result": verdict, "criteria": clean})
