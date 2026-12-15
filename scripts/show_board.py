#!/usr/bin/env python3
"""Replay a scenario board in time order.  .venv/bin/python scripts/show_board.py [run_id]
Without run_id: list the runs in var/board/."""
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "agents"))
import orchestrator as orch  # noqa: E402


def main(argv: list[str]) -> int:
    if not argv:
        for p in sorted(orch.board_path("x").parent.glob("*.jsonl")):
            print(p.stem)
        return 0
    path = orch.board_path(argv[0])
    if not path.exists():
        print(f"no board for run {argv[0]}", file=sys.stderr)
        return 1
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            print(orch.format_event(json.loads(line)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
