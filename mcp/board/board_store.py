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

ROLES = ("deploy", "zabbix", "dev", "chief", "orchestrator")
KIND_OF_ROLE = {"deploy": "배포", "zabbix": "관찰", "dev": "진단", "orchestrator": "결정"}
RESULTS = {
    "배포": {"started", "completed", "rolled_back", "failed"},
    "관찰": {"PASS", "FAIL"},
    "진단": {None},
    "결정": {None},
}
CRITERIA = ("accuracy", "consistency", "evidence", "completeness", "speed")
CRITERIA_KO = {"accuracy": "정확성", "consistency": "일관성", "evidence": "근거성",
               "completeness": "완전성", "speed": "신속성"}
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
    def __init__(self, path: Path, role: str, base_dir: Path | None = None) -> None:
        if role not in ROLES:
            raise BoardError(f"unknown role {role!r}")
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
        allowed = KIND_OF_ROLE.get(self.role)
        if allowed is None:
            raise BoardError(f"role {self.role} cannot post events")
        if kind != allowed:
            raise BoardError(f"role {self.role} may post only kind '{allowed}'")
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
        if not isinstance(criteria, dict) or set(criteria) != set(CRITERIA):
            raise BoardError(f"criteria must have exactly these keys: {', '.join(CRITERIA)}")
        clean = {}
        for k in CRITERIA:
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
