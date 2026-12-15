"""Shared agent loop for the scenario agents (deploy, zabbix, dev, chief).

Enforcement (SPEC 5/6): only the role's MCP servers are started; the model sees only the
role's tools; any other tool name is refused without being executed. The board server is
started with BOARD_ROLE / BOARD_RUN_ID, so the agent cannot choose its author or board file.

Limits: per-role API and tool calls (roles.py) and the scenario-wide budget (budget.py).
Every Claude call is logged to var/usage.jsonl with the model that actually answered
(the chief uses server-side refusal fallback, so another model may answer).
"""
from __future__ import annotations

import json
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

import anthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from common.budget import ScenarioBudget
from common.roles import FIX_ROLE_OF, ROLES, SERVERS, Role, model_for, select_tools
from common.usage_log import UsageLog

TOOL_RESULT_MAX_CHARS = 20_000
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class AgentResult:
    role: str
    outcome: str
    answer: str = ""
    api_calls: int = 0
    tool_calls: int = 0
    duration_s: float = 0.0
    served_models: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome == "done"


def text_of(content) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text").strip()


def _iterations(usage) -> list[dict]:
    out = []
    for it in getattr(usage, "iterations", None) or []:
        out.append({"type": getattr(it, "type", None), "model": getattr(it, "model", None),
                    "input_tokens": getattr(it, "input_tokens", None),
                    "output_tokens": getattr(it, "output_tokens", None)})
    return out


def _trace(role: str, msg: str) -> None:
    print(f"    · {role}: {msg}", file=sys.stderr, flush=True)


async def _create(claude, role: Role, model: str, effort: str, system: str, tools: list, messages: list):
    if role.uses_fallback:
        # Sonnet 5.5 / Opus 5.5: on a safety refusal the API re-runs the request on a fallback model
        return await claude.beta.messages.create(
            model=model, max_tokens=8000 if role.chief else role.max_tokens, system=system, tools=tools,
            messages=messages, output_config={"effort": effort}, betas=[FALLBACK_BETA], fallbacks="default")
    return await claude.messages.create(
        model=model, max_tokens=role.max_tokens, system=system, tools=tools, messages=messages,
        output_config={"effort": effort})


async def run_agent(role_name: str, task: str, *, run_id: str, env: dict[str, str],
                    budget: ScenarioBudget, claude) -> AgentResult:
    role = ROLES[role_name]
    model, effort = model_for(role, env)
    log = UsageLog(run_id, role.name, model)
    res = AgentResult(role.name, "unknown")
    started = time.monotonic()

    async with AsyncExitStack() as stack:
        sessions, listed = {}, {}
        for name in role.servers:
            spec = SERVERS[name]
            senv = {k: env[k] for k in spec.env_keys if k in env}
            if name == "board":
                senv |= {"BOARD_ROLE": role.author, "BOARD_RUN_ID": run_id}
            elif name == "fix":
                senv |= {"FIX_ROLE": FIX_ROLE_OF[role.name], "FIX_RUN_ID": run_id}
            elif name == "deploy":
                senv |= {"DEPLOY_RUN_ID": run_id}
            params = StdioServerParameters(command=sys.executable, args=[str(spec.script)], env=senv)
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            sessions[name] = session
            listed[name] = (await session.list_tools()).tools
        available = select_tools(role, listed)
        tools = [{"name": n, "description": t.description or "", "input_schema": t.input_schema}
                 for n, (_, t) in sorted(available.items())]
        messages = [{"role": "user", "content": task}]

        for call_no in range(1, role.max_api_calls + 1):
            why = budget.refusal(role.chief)
            if why:
                res.outcome = f"budget: {why}"
                break
            try:
                resp = await _create(claude, role, model, effort, role.prompt, tools, messages)
            except anthropic.RateLimitError:
                res.outcome = "error: rate limited"
                break
            except anthropic.APIStatusError as e:
                res.outcome = f"error: API status {e.status_code}"
                break
            except anthropic.APIConnectionError:
                res.outcome = "error: connection"
                break

            served = getattr(resp, "model", model)
            if served not in res.served_models:
                res.served_models.append(served)
            budget.record(role.name, served, resp.usage)
            extra = {"iterations": _iterations(resp.usage)} if role.uses_fallback else {}
            log.record_call(call_no, resp.usage, resp.stop_reason, served_model=served, **extra)
            res.api_calls += 1

            if resp.stop_reason == "refusal":
                cat = resp.stop_details.category if getattr(resp, "stop_details", None) else None
                res.outcome = f"refusal ({cat})"
                break
            if resp.stop_reason in ("end_turn", "max_tokens", "stop_sequence"):
                res.answer = text_of(resp.content)
                res.outcome = "done" if resp.stop_reason == "end_turn" else resp.stop_reason
                break
            if resp.stop_reason != "tool_use":
                res.answer = text_of(resp.content)
                res.outcome = f"stopped: {resp.stop_reason}"
                break
            if call_no == role.max_api_calls:
                res.outcome = "limit: max API calls reached"
                break

            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for block in resp.content:
                if getattr(block, "type", None) != "tool_use":
                    continue
                if block.name not in available:
                    _trace(role.name, f"REFUSED tool {block.name} (not allowed for this role)")
                    results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                    "content": f"tool '{block.name}' is not available to the {role.name} agent"})
                    continue
                if res.tool_calls >= role.max_tool_calls:
                    results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                    "content": "tool call limit reached; finish with what you have"})
                    continue
                res.tool_calls += 1
                _trace(role.name, f"{block.name} {json.dumps(block.input, ensure_ascii=False)[:160]}")
                server = available[block.name][0]
                try:
                    r = await sessions[server].call_tool(block.name, block.input)
                    body = "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")
                    if r.is_error:
                        _trace(role.name, f"  ↳ error: {body[:160]}")
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "is_error": bool(r.is_error), "content": body[:TOOL_RESULT_MAX_CHARS]})
                except Exception as e:  # MCP transport failure: report it to the model
                    results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                    "content": f"tool failed: {type(e).__name__}"})
            messages.append({"role": "user", "content": results})

    res.duration_s = round(time.monotonic() - started, 1)
    log.record_summary(res.outcome, res.tool_calls, duration_s=res.duration_s, served_models=res.served_models)
    return res


def make_client(env: dict[str, str], chief: bool = False):
    return anthropic.AsyncAnthropic(api_key=env["ANTHROPIC_API_KEY"], timeout=120.0 if chief else 60.0,
                                    max_retries=2)
