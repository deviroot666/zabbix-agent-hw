"""Read-only access to a fixed set of log files, chosen by name (never by path).

Limits: at most MAX_SCAN_BYTES read from the end of each file, LINE_MAX_CHARS per line,
OUTPUT_MAX_BYTES per answer. Every returned line goes through shared.masking.mask.
No regex input (plain substring search only), so no catastrophic backtracking.
"""
from __future__ import annotations

import json
import os
import stat
import sys
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(REPO_ROOT))  # append: never shadow the mcp SDK with the repo's mcp/ folder
from shared.masking import mask  # noqa: E402

KST = timezone(timedelta(hours=9))
MAX_SCAN_BYTES = 2_000_000
LINE_MAX_CHARS = 2000
OUTPUT_MAX_BYTES = 64_000
TAIL_DEFAULT, TAIL_MAX = 50, 500
MATCH_DEFAULT, MATCH_MAX = 50, 200
QUERY_MAX_CHARS = 100
LEVELS = ("ERROR", "WARNING", "WARN", "INFO", "CRITICAL")

# name -> (description, [current file, rotated file])
DEFAULT_LOGS: dict[str, tuple[str, list[Path]]] = {
    "syslog": ("host system log (server time, +08:00)",
               [Path("/var/log/syslog"), Path("/var/log/syslog.1")]),
    "testapp": ("test app log (+09:00)",
                [Path("/var/log/testapp/app.log"), Path("/var/log/testapp/app.log.1")]),
    "deploy": ("test app deploy/rollback history, one JSON object per line",
               [REPO_ROOT / "var" / "deploy_history.jsonl"]),
    "testapp-candidate": ("fix candidate of the test app, only during a fix scenario (+09:00)",
                          [Path("/var/log/testapp-candidate/app.log"),
                           Path("/var/log/testapp-candidate/app.log.1")]),
}


class LogError(Exception):
    pass


def _clamp(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(v)))


def _clip(line: str) -> str:
    line = line.rstrip("\r\n")
    clipped = line[:LINE_MAX_CHARS] + (" …[cut]" if len(line) > LINE_MAX_CHARS else "")
    return mask(clipped)


def _fit(lines: list[str]) -> tuple[list[str], bool]:
    """Drop the oldest lines until the JSON payload stays under OUTPUT_MAX_BYTES."""
    out, size, cut = [], 0, False
    for line in reversed(lines):
        n = len(line.encode("utf-8")) + 8
        if size + n > OUTPUT_MAX_BYTES:
            cut = True
            break
        out.append(line)
        size += n
    return list(reversed(out)), cut


class LogRegistry:
    def __init__(self, logs: dict[str, tuple[str, list[Path]]] | None = None) -> None:
        self.logs = logs if logs is not None else DEFAULT_LOGS

    def _path(self, name: str, index: int) -> Path | None:
        if name not in self.logs:
            raise LogError(f"unknown log '{name}'. allowed: {', '.join(sorted(self.logs))}")
        files = self.logs[name][1]
        if index >= len(files):
            return None
        p = files[index]
        if not os.path.lexists(p):
            return None
        if p.is_symlink() or os.path.realpath(p) != str(p):
            raise LogError(f"refusing {name}: path is a link or not canonical")
        if not stat.S_ISREG(p.stat().st_mode):
            raise LogError(f"refusing {name}: not a regular file")
        return p

    def _read_tail(self, p: Path) -> tuple[list[str], int, bool]:
        size = p.stat().st_size
        start = max(0, size - MAX_SCAN_BYTES)
        try:
            with open(p, "rb") as f:
                f.seek(start)
                data = f.read(MAX_SCAN_BYTES)
        except PermissionError:
            raise LogError(f"no read permission: {p.name}") from None
        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        if start > 0 and lines:
            lines = lines[1:]  # first line is probably partial
        return lines, len(data), start > 0

    def list_logs(self) -> str:
        out = []
        for name, (desc, files) in sorted(self.logs.items()):
            entry = {"name": name, "description": desc, "files": []}
            for i, f in enumerate(files):
                try:
                    p = self._path(name, i)
                except LogError as e:
                    entry["files"].append({"file": f.name, "error": str(e)})
                    continue
                if p is None:
                    entry["files"].append({"file": f.name, "exists": False})
                    continue
                st = p.stat()
                entry["files"].append({
                    "file": p.name, "exists": True, "rotated": i > 0, "size_bytes": st.st_size,
                    "modified": datetime.fromtimestamp(st.st_mtime, KST).isoformat(timespec="seconds"),
                    "readable": os.access(p, os.R_OK),
                })
            out.append(entry)
        return json.dumps({"logs": out}, ensure_ascii=False)

    def tail_log(self, name: str, lines: int = TAIL_DEFAULT) -> str:
        lines = _clamp(lines, 1, TAIL_MAX)
        p = self._path(name, 0)
        if p is None:
            raise LogError(f"log '{name}' has no file yet")
        raw, scanned, partial = self._read_tail(p)
        picked, cut = _fit([_clip(l) for l in raw[-lines:]])
        return json.dumps({
            "name": name, "file": p.name, "requested": lines, "count": len(picked),
            "truncated": cut or (partial and len(raw) < lines),
            "lines": picked,
        }, ensure_ascii=False)

    def search_log(self, name: str, query: str, level: str | None = None,
                   max_matches: int = MATCH_DEFAULT, include_rotated: bool = False) -> str:
        query = (query or "").strip()
        if not query or len(query) > QUERY_MAX_CHARS:
            raise LogError(f"query must be 1..{QUERY_MAX_CHARS} characters (plain text, not regex)")
        if level is not None:
            level = level.upper()
            if level not in LEVELS:
                raise LogError(f"level must be one of {', '.join(LEVELS)}")
        max_matches = _clamp(max_matches, 1, MATCH_MAX)
        q = query.lower()
        indexes = [1, 0] if include_rotated else [0]  # oldest first
        found: deque[dict] = deque(maxlen=max_matches)
        total, scanned_total, files = 0, 0, []
        for idx in indexes:
            p = self._path(name, idx)
            if p is None:
                continue
            raw, scanned, _ = self._read_tail(p)
            scanned_total += scanned
            files.append(p.name)
            for line in raw:
                if q not in line.lower():
                    continue
                if level and f" {level} " not in f" {line} ":
                    continue
                total += 1
                found.append({"file": p.name, "line": _clip(line)})
        if not files:
            raise LogError(f"log '{name}' has no file yet")
        matches = list(found)
        texts, cut = _fit([m["line"] for m in matches])
        matches = matches[len(matches) - len(texts):]
        return json.dumps({
            "name": name, "files": files, "query": query, "level": level,
            "scanned_bytes": scanned_total, "match_count": total, "returned": len(matches),
            "truncated": cut or total > len(matches),
            "matches": matches,
        }, ensure_ascii=False)
