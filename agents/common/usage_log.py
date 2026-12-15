"""Token usage log: one JSON line per Claude API call, plus one summary line per run.
Prices are not applied here (not yet confirmed); compare token totals with the Console."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from common.envfile import REPO_ROOT

LOG_DIR = REPO_ROOT / "var"
LOG_PATH = LOG_DIR / "usage.jsonl"


class UsageLog:
    def __init__(self, run_id: str, agent: str, model: str) -> None:
        self.run_id, self.agent, self.model = run_id, agent, model
        self.totals = {"input_tokens": 0, "output_tokens": 0,
                       "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        self.api_calls = 0
        LOG_DIR.mkdir(mode=0o700, exist_ok=True)

    def _write(self, rec: dict) -> None:
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "run_id": self.run_id, "agent": self.agent, "model": self.model, **rec}
        fd = os.open(LOG_PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def record_call(self, call_no: int, usage, stop_reason: str | None,
                    served_model: str | None = None, **extra) -> None:
        """served_model: the model that actually produced the response (differs from the
        requested model when a server-side fallback answered). Logged only when given."""
        self.api_calls += 1
        row = {}
        for k in self.totals:
            v = getattr(usage, k, None) or 0
            row[k] = v
            self.totals[k] += v
        if served_model is not None:
            row["served_model"] = served_model
            row["fallback"] = served_model != self.model
        self._write({"type": "call", "call_no": call_no, "stop_reason": stop_reason, **row, **extra})

    def record_summary(self, outcome: str, tool_calls: int, **extra) -> dict:
        rec = {"type": "run_summary", "outcome": outcome, "api_calls": self.api_calls,
               "tool_calls": tool_calls, **self.totals, **extra}
        self._write(rec)
        return rec
