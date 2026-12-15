"""Read-only data layer of the dashboard (SPEC 16, phase 1: board, verdict, run list).

Source: <var>/board/<run_id>.jsonl (mcp/board/board_store.py). The var/ directory is an argument
so tests can use fixtures.

Rules:
- files are only opened for reading; nothing is created, written or deleted
  (board_store.Board is never instantiated: its constructor creates the directory)
- run ids are checked against a fixed pattern, and the resolved path must sit directly in
  the board directory
- every text passes shared.masking.mask and a length cap before it leaves this module
- each file is read up to a size cap; parsed results are cached by (mtime, size)
- unknown kinds, results, authors and criteria are passed through as they are
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
# append, never insert: the repo's mcp/ folder must not shadow the installed mcp SDK
for _p in (REPO_ROOT, REPO_ROOT / "mcp" / "board"):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))
from shared.masking import mask  # noqa: E402
from board_store import CRITERIA, CRITERIA_KO  # noqa: E402

RUN_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
RUN_ID_PARTS = re.compile(r"(\d{8})-(\d{6})-(.+)-([0-9a-f]{4})")

CRITERIA_LABELS = {**CRITERIA_KO, "fix_safety": "수정 안전성"}
CRITERIA_ORDER = (*CRITERIA, "fix_safety")
VERDICT_KIND = "평가"

BOARD_MAX_BYTES = 4_000_000
TEXT_MAX = 4000
SHORT_MAX = 200
RAW_MAX = 20000
EVIDENCE_MAX = 20
BOARD_PAGE_MAX = 500
RUNS_MAX = 200
SINCE_MAX = 10**6
ACTIVE_WINDOW_S = 15 * 60


class DataError(ValueError):
    """Bad input (run id, parameter). Safe to show."""


class NotFound(LookupError):
    pass


# ---- text helpers ------------------------------------------------------------------------
def text(value, limit: int = TEXT_MAX) -> str | None:
    """Mask, then cut. None stays None. Raw input is cut generously first (bounded work);
    the final cut is far shorter, so a secret split at the first cut is never shown."""
    if value is None:
        return None
    # agents sometimes write JSON-escaped quotes (backslash + quote) into free text: show them as plain quotes
    s = mask(str(value)[:RAW_MAX]).replace('\\"', '"')
    return s if len(s) <= limit else s[:limit] + " …[cut]"


def short(value) -> str | None:
    return text(value, SHORT_MAX)


def as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def order_criteria(keys) -> list[str]:
    keys = list(dict.fromkeys(keys))
    known = [k for k in CRITERIA_ORDER if k in keys]
    return known + [k for k in keys if k not in CRITERIA_ORDER]


def criterion_label(key: str) -> str:
    return CRITERIA_LABELS.get(key) or short(key) or ""


def check_run_id(run_id) -> str:
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise DataError("run_id may contain only letters, digits, - and _ (max 100)")
    return run_id


def scenario_of(run_id: str) -> str | None:
    m = RUN_ID_PARTS.fullmatch(run_id)
    return m.group(3) if m else None


# ---- file reading --------------------------------------------------------------------------
def read_tail_bytes(path: Path, max_bytes: int) -> bytes:
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        if size <= max_bytes:
            f.seek(0)
            return f.read()
        f.seek(size - max_bytes)
        data = f.read()
    nl = data.find(b"\n")
    return data[nl + 1:] if nl >= 0 else b""  # drop the partial first line


def parse_jsonl(data: bytes) -> list[dict]:
    out = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue  # broken line, or a line being written right now
        if isinstance(obj, dict):
            out.append(obj)
    return out


AUTHOR_KO = {"deploy": "배포", "zabbix": "Zabbix", "dev": "개발", "review": "검토", "chief": "총괄",
             "orchestrator": "진행"}
DRY_RUN_MARK = "[dry-run]"


def author_label(author: str) -> str:
    """Korean label for a known board role; unknown authors are shown as they are."""
    return AUTHOR_KO.get(author, author)


def is_dry_run(events: list[dict]) -> bool:
    """Scripted (--dry-run) runs: their agents prefix every record with [dry-run]."""
    return any(e["content"].startswith(DRY_RUN_MARK) for e in events)


def clean_event(e: dict) -> dict:
    ev = e.get("evidence")
    ev = ev if isinstance(ev, list) else ([] if ev is None else [ev])
    out = {
        "id": as_int(e.get("id")),
        "ts": short(e.get("ts")) or "",
        "author": short(e.get("author")) or "",
        "author_label": author_label(short(e.get("author")) or ""),
        "kind": short(e.get("kind")) or "",
        "result": short(e.get("result")),
        "content": text(e.get("content")) or "",
        "evidence": [text(x, 1000) for x in ev[:EVIDENCE_MAX]],
        "evidence_cut": len(ev) > EVIDENCE_MAX,
    }
    crit = e.get("criteria")
    if isinstance(crit, dict):
        rows = []
        for k in order_criteria(str(k) for k in crit):
            c = crit.get(k)
            c = c if isinstance(c, dict) else {"verdict": None, "reason": c}
            rows.append({"key": short(k), "label": criterion_label(k),
                         "verdict": short(c.get("verdict")), "reason": text(c.get("reason"), 2000) or ""})
        out["criteria"] = rows
    return out


class DataSource:
    def __init__(self, var_dir: Path, now=time.time, active_window_s: int = ACTIVE_WINDOW_S) -> None:
        self.var_dir = Path(var_dir)
        self.board_dir = self.var_dir / "board"
        self.now, self.active_window_s = now, active_window_s
        self._cache: dict[str, tuple[tuple[int, int], list[dict]]] = {}
        self._lock = threading.Lock()

    def board_file(self, run_id: str) -> Path:
        check_run_id(run_id)
        path = self.board_dir / f"{run_id}.jsonl"
        try:
            if path.resolve().parent != self.board_dir.resolve():
                raise DataError("path outside the board directory")
        except OSError:
            raise DataError("bad path") from None
        return path

    def _events(self, path: Path) -> list[dict]:
        """Parsed, masked records; parsed again only when mtime or size changed."""
        try:
            st = path.stat()
        except OSError:
            return []
        sig = (st.st_mtime_ns, st.st_size)
        with self._lock:
            hit = self._cache.get(str(path))
            if hit and hit[0] == sig:
                return hit[1]
        events = [clean_event(e) for e in parse_jsonl(read_tail_bytes(path, BOARD_MAX_BYTES))]
        with self._lock:
            self._cache[str(path)] = (sig, events)
        return events

    def _state(self, path: Path, events: list[dict]) -> dict:
        finished = any(e["kind"] == VERDICT_KIND for e in events)
        try:
            age = self.now() - path.stat().st_mtime
        except OSError:
            age = float("inf")
        active = not finished and age <= self.active_window_s
        status = "완료" if finished else ("진행 중" if active else "평가 없음")
        return {"finished": finished, "active": active, "status": status, "dry_run": is_dry_run(events)}

    def _load(self, run_id: str) -> tuple[Path, list[dict]]:
        path = self.board_file(run_id)
        if not path.is_file():
            raise NotFound(f"no board for run {run_id}")
        return path, self._events(path)

    def board(self, run_id: str, since: int = 0, limit: int = BOARD_PAGE_MAX) -> dict:
        path, events = self._load(run_id)
        since = as_int(since, -1)
        if not 0 <= since <= SINCE_MAX:
            raise DataError(f"since must be 0..{SINCE_MAX}")
        limit = max(1, min(BOARD_PAGE_MAX, as_int(limit, BOARD_PAGE_MAX)))
        new = [e for e in events if e["id"] > since]
        verdict = next((e for e in reversed(events) if e["kind"] == VERDICT_KIND), None)
        return {"run_id": run_id, "scenario": short(scenario_of(run_id)), **self._state(path, events),
                "events": new[:limit], "truncated": len(new) > limit,
                "last_id": max((e["id"] for e in events), default=0), "verdict": verdict}

    def run_summary(self, run_id: str) -> dict:
        path, events = self._load(run_id)
        verdict = next((e for e in reversed(events) if e["kind"] == VERDICT_KIND), None)
        return {
            "run_id": run_id, "scenario": short(scenario_of(run_id)), **self._state(path, events),
            "started": events[0]["ts"] if events else "", "last": events[-1]["ts"] if events else "",
            "records": len(events), "verdict": verdict["result"] if verdict else None,
            "rolled_back": any(e["kind"] == "배포" and e["result"] == "rolled_back" for e in events),
        }

    def run_ids(self) -> list[str]:
        if not self.board_dir.is_dir():
            return []
        ids = [p.stem for p in self.board_dir.glob("*.jsonl") if p.is_file() and RUN_ID_RE.fullmatch(p.stem)]
        return sorted(ids, reverse=True)  # run ids start with the start time

    def runs(self, limit: int = RUNS_MAX) -> dict:
        ids = self.run_ids()
        return {"runs": [self.run_summary(r) for r in ids[:limit]], "total": len(ids),
                "truncated": len(ids) > limit}
