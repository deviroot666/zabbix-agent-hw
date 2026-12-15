"""Scenario-wide limits on Claude API calls and input tokens, shared by all agents of one run.
A part of the call budget is reserved for the chief so the evaluation can always run."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ScenarioBudget:
    max_api_calls: int = 30
    chief_reserve: int = 4
    max_input_tokens: int = 300_000
    api_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    by_role: dict = field(default_factory=dict)

    def refusal(self, chief: bool) -> str | None:
        """None if one more call is allowed, else the reason."""
        limit = self.max_api_calls if chief else self.max_api_calls - self.chief_reserve
        if self.api_calls >= limit:
            return f"scenario API call limit reached ({self.api_calls}/{limit})"
        if not chief and self.input_tokens >= self.max_input_tokens:
            return f"scenario input token limit reached ({self.input_tokens}/{self.max_input_tokens})"
        return None

    def record(self, role: str, model: str, usage) -> None:
        inp = (getattr(usage, "input_tokens", 0) or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0) \
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
        out = getattr(usage, "output_tokens", 0) or 0
        self.api_calls += 1
        self.input_tokens += inp
        self.output_tokens += out
        r = self.by_role.setdefault(role, {"api_calls": 0, "input_tokens": 0, "output_tokens": 0, "models": []})
        r["api_calls"] += 1
        r["input_tokens"] += inp
        r["output_tokens"] += out
        if model not in r["models"]:
            r["models"].append(model)
