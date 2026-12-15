"""Role table: which MCP servers and tools each agent may use, its model and its limits.

This table is the code-level enforcement of SPEC 5/6: the runner starts only the servers
listed for a role, shows the model only the listed tools, and refuses any other tool name.
The board server additionally checks the role it was started with (BOARD_ROLE).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from common.envfile import REPO_ROOT

PROMPT_DIR = REPO_ROOT / "agents" / "prompts"
WORKER_MODEL_DEFAULT = "claude-haiku-5-5"
CHIEF_MODEL_DEFAULT = "claude-sonnet-5-5"


@dataclass(frozen=True)
class Server:
    script: Path
    env_keys: tuple[str, ...]  # settings copied from .env into the server process (never the Anthropic key)


SERVERS = {
    "zabbix": Server(REPO_ROOT / "mcp" / "zabbix" / "server.py",
                     ("ZABBIX_URL", "ZABBIX_API_TOKEN", "ZABBIX_TIMEOUT_S", "DISPLAY_TZ")),
    "logs": Server(REPO_ROOT / "mcp" / "logs" / "server.py", ()),
    "deploy": Server(REPO_ROOT / "mcp" / "deploy" / "server.py", ()),
    "board": Server(REPO_ROOT / "mcp" / "board" / "server.py", ()),  # + BOARD_ROLE, BOARD_RUN_ID
    "fix": Server(REPO_ROOT / "mcp" / "fix" / "server.py", ()),      # + FIX_ROLE, FIX_RUN_ID
}
FIX_MODEL_DEFAULT = "claude-sonnet-5-5"
REVIEW_MODEL_DEFAULT = "claude-opus-5-5"

BOARD_WORKER_TOOLS = frozenset({"post_event", "get_events"})


@dataclass(frozen=True)
class Role:
    name: str
    servers: tuple[str, ...]
    tools: frozenset[str]
    max_api_calls: int
    max_tool_calls: int
    chief: bool = False
    board_role: str = ""           # author on the board (default: the role name)
    model_env: tuple[str, str, str, str] | None = None  # (model var, default, effort var, default)
    fallback: bool = False         # server-side refusal fallback (Sonnet/Opus 5.5)
    max_tokens: int = 4000

    @property
    def author(self) -> str:
        return self.board_role or self.name

    @property
    def uses_fallback(self) -> bool:
        return self.chief or self.fallback

    @property
    def prompt(self) -> str:
        common = (PROMPT_DIR / "common.md").read_text(encoding="utf-8")
        own = (PROMPT_DIR / f"{self.name}.md").read_text(encoding="utf-8")
        return own if self.chief else common + "\n\n" + own


ROLES: dict[str, Role] = {
    "deploy": Role("deploy", ("deploy", "board"),
                   frozenset({"current_version", "deploy", "rollback", "promote_candidate"}) | BOARD_WORKER_TOOLS, 4, 4),
    "zabbix": Role("zabbix", ("zabbix", "board"),
                   frozenset({"get_problems", "get_host_status", "get_item_history"}) | BOARD_WORKER_TOOLS, 6, 8),
    "dev": Role("dev", ("logs", "board"),
                frozenset({"list_logs", "tail_log", "search_log"}) | BOARD_WORKER_TOOLS, 8, 10),
    "chief": Role("chief", ("board",), frozenset({"get_events", "write_verdict"}), 4, 3, chief=True),
    # automatic fix stage (SPEC 17). The fixer writes on the board as "dev" (same seat, different model).
    "fixer": Role("fixer", ("fix", "board"),
                  frozenset({"read_source", "submit_patch", "run_tests", "decline_patch"}) | BOARD_WORKER_TOOLS,
                  8, 8, board_role="dev", fallback=True, max_tokens=8000,
                  model_env=("AGENT_FIX_MODEL", FIX_MODEL_DEFAULT, "AGENT_FIX_EFFORT", "medium")),
    "review": Role("review", ("fix", "board"),
                   frozenset({"read_source", "get_patch", "get_test_result"}) | BOARD_WORKER_TOOLS,
                   5, 6, fallback=True, max_tokens=8000,
                   model_env=("AGENT_REVIEW_MODEL", REVIEW_MODEL_DEFAULT, "AGENT_REVIEW_EFFORT", "medium")),
}
FIX_ROLE_OF = {"fixer": "dev", "review": "review"}  # FIX_ROLE given to the fix server


def model_for(role: Role, env: dict[str, str]) -> tuple[str, str]:
    """(model, effort) for a role. Workers share AGENT_MODEL/AGENT_EFFORT; the chief, the fixer and
    the reviewer have their own settings."""
    if role.model_env:
        mv, md, ev, ed = role.model_env
        return env.get(mv, md), env.get(ev, ed)
    if role.chief:
        return env.get("AGENT_CHIEF_MODEL", CHIEF_MODEL_DEFAULT), env.get("AGENT_CHIEF_EFFORT", "medium")
    return env.get("AGENT_MODEL", WORKER_MODEL_DEFAULT), env.get("AGENT_EFFORT", "low")


def select_tools(role: Role, listed: dict[str, list]) -> dict[str, tuple[str, object]]:
    """From {server: [mcp Tool]} keep only the role's tools. Returns {tool name: (server, tool)}."""
    out: dict[str, tuple[str, object]] = {}
    for server, tools in listed.items():
        if server not in role.servers:
            raise RuntimeError(f"server {server} is not allowed for role {role.name}")
        for t in tools:
            if t.name not in role.tools:
                continue
            if t.name in out:
                raise RuntimeError(f"tool name {t.name} offered by two servers")
            out[t.name] = (server, t)
    missing = role.tools - set(out)
    if missing:
        raise RuntimeError(f"role {role.name}: tools not offered by its servers: {sorted(missing)}")
    return out
