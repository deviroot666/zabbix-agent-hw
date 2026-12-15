#!/usr/bin/env python3
"""Convert a saved run report (docs/runs/<run_id>.md, made by orchestrator.report_markdown) back
into the dashboard's input file, so a real run can be shown or exported without the server.

  python dashboard/md_to_fixture.py docs/runs/<run_id>.md OUT_VAR_DIR

Writes OUT_VAR_DIR/board/<run_id>.jsonl (refuses to overwrite an existing file).
Only what the report contains is used; nothing is made up. Known losses of the report format:
- board times are HH:MM:SS; the date and offset come from the report's start time
- newlines inside board texts were turned into spaces by the report
Token usage is not converted (phase 1 shows no usage).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

CRITERIA_FROM_KO = {"정확성": "accuracy", "일관성": "consistency", "근거성": "evidence",
                    "완전성": "completeness", "신속성": "speed", "수정 안전성": "fix_safety"}
CELL_SPLIT = re.compile(r"(?<!\\)\|")


def cells(line: str) -> list[str]:
    parts = CELL_SPLIT.split(line.strip())
    return [p.strip().replace("\\|", "|") for p in parts[1:-1]]


def table_after(lines: list[str], heading_prefix: str) -> list[list[str]]:
    """Rows of the first markdown table after the heading (header and separator skipped)."""
    for i, line in enumerate(lines):
        if line.startswith(heading_prefix):
            rows, started = [], False
            for row in lines[i + 1:]:
                if row.startswith("|"):
                    started = True
                    rows.append(cells(row))
                elif started or row.startswith("#"):
                    break
            return rows[2:]
    return []


def convert(md_text: str) -> tuple[str, list[dict]]:
    lines = md_text.splitlines()
    m = re.match(r"# 시나리오 실행 (\S+)", lines[0])
    if not m:
        raise ValueError("not a run report (first line)")
    run_id = m.group(1)
    head = next(line for line in lines if line.startswith("- 시나리오:"))
    start = re.search(r"시작 (\d{4}-\d{2}-\d{2})T[\d:]+([+-]\d{2}:\d{2})", head)
    date, offset = start.group(1), start.group(2)

    verdict_res, verdict_text = None, ""
    for i, line in enumerate(lines):
        vm = re.match(r"## 총괄 평가: \*\*(\w+)\*\*", line)
        if vm:
            verdict_res = vm.group(1)
            verdict_text = next((x for x in lines[i + 1:] if x.strip()), "")
            break
    criteria = {}
    for row in table_after(lines, "## 총괄 평가"):
        key = CRITERIA_FROM_KO.get(row[0], row[0])
        criteria[key] = {"verdict": row[1], "reason": row[2]}

    events = []
    for row in table_after(lines, "## board 기록"):
        rid, t, author, kind, result, content, evidence = row[:7]
        e = {"id": int(rid), "ts": f"{date}T{t}{offset}", "author": author, "kind": kind,
             "content": content, "evidence": [x for x in evidence.split("<br>") if x] if evidence else [],
             "result": result or None}
        if kind == "평가" and criteria:
            e["result"] = result or verdict_res
            e["criteria"] = criteria
        events.append(e)

    return run_id, events


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    src, out = Path(argv[0]), Path(argv[1])
    run_id, events = convert(src.read_text(encoding="utf-8"))
    target = out / "board" / f"{run_id}.jsonl"
    if target.exists():
        print(f"{target} exists; not overwriting", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
    print(f"{run_id}: {len(events)} board records -> {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
