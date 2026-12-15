"""G3: answers "what is the server's state now?" using the zabbix MCP tools.

Run on the server:  .venv/bin/python agents/status_agent.py ["question"]
Secrets come from <repo>/.env (mode 600). The Anthropic key stays in this process;
the MCP subprocess only receives the Zabbix settings.
Limits: AGENT_MAX_API_CALLS (default 6) Claude calls and AGENT_MAX_TOOL_CALLS (default 10)
tool calls per run. Every Claude call is logged to var/usage.jsonl.
"""
from __future__ import annotations

import asyncio
import resource
import sys
import uuid
from pathlib import Path

import anthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from common.envfile import REPO_ROOT, load_env
from common.usage_log import LOG_PATH, UsageLog

AGENT_NAME = "status"
DEFAULT_QUESTION = "지금 서버 상태를 알려줘."
TOOL_RESULT_MAX_CHARS = 20_000
SYSTEM_PROMPT = """You are the Zabbix status agent for one small Ubuntu server.
Use the zabbix tools to look at real data before answering: host availability,
open problems, and recent values of relevant items (the syslog item key is
"log[/host/var/log/syslog,,,,skip]" on host "Zabbix server").
Time zones: the "clock" fields from the tools are in Asia/Seoul (+09:00), but timestamps
written inside syslog lines are server time (+08:00). 10:17:17+09:00 and 09:17:01+08:00 are
only 16 seconds apart, not one hour; compare times with their offsets.
Answer in Korean, briefly. Quote concrete values with their timestamps and say which
tool they came from. If a tool fails or data is missing, say so instead of guessing.
You can only read data; never suggest that you changed anything."""


def text_of(content) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text").strip()


async def main(question: str) -> int:
    env = load_env()
    model = env.get("AGENT_MODEL", "claude-haiku-5-5")
    effort = env.get("AGENT_EFFORT", "low")
    max_api_calls = int(env.get("AGENT_MAX_API_CALLS", "6"))
    max_tool_calls = int(env.get("AGENT_MAX_TOOL_CALLS", "10"))
    if not env.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY가 .env에 없습니다. scripts/set-secret.sh로 넣으세요.", file=sys.stderr)
        return 2

    run_id = uuid.uuid4().hex[:12]
    log = UsageLog(run_id, AGENT_NAME, model)
    claude = anthropic.AsyncAnthropic(api_key=env["ANTHROPIC_API_KEY"], timeout=60.0, max_retries=2)

    mcp_env = {k: env[k] for k in ("ZABBIX_URL", "ZABBIX_API_TOKEN", "ZABBIX_TIMEOUT_S", "DISPLAY_TZ") if k in env}
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(REPO_ROOT / "mcp" / "zabbix" / "server.py")],
        env=mcp_env,
    )

    outcome, answer, tool_calls = "unknown", "", 0
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            tools = [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                     for t in listed.tools]
            messages = [{"role": "user", "content": question}]

            for call_no in range(1, max_api_calls + 1):
                try:
                    resp = await claude.messages.create(
                        model=model,
                        max_tokens=4000,  # thinking counts toward this on Haiku 5.5
                        system=SYSTEM_PROMPT,
                        tools=tools,
                        messages=messages,
                        output_config={"effort": effort},
                    )
                except anthropic.RateLimitError:
                    outcome = "error: rate limited"
                    break
                except anthropic.APIStatusError as e:
                    outcome = f"error: API status {e.status_code}"
                    break
                except anthropic.APIConnectionError:
                    outcome = "error: connection"
                    break

                log.record_call(call_no, resp.usage, resp.stop_reason)

                if resp.stop_reason == "refusal":
                    cat = resp.stop_details.category if resp.stop_details else None
                    outcome = f"refusal ({cat})"
                    break
                if resp.stop_reason in ("end_turn", "max_tokens", "stop_sequence"):
                    answer = text_of(resp.content)
                    outcome = "done" if resp.stop_reason == "end_turn" else resp.stop_reason
                    break
                if resp.stop_reason != "tool_use":
                    answer = text_of(resp.content)
                    outcome = f"stopped: {resp.stop_reason}"
                    break

                if call_no == max_api_calls:
                    # no API call left to send the results back: don't run the tools for nothing
                    outcome = "limit: max API calls reached"
                    break
                messages.append({"role": "assistant", "content": resp.content})
                results = []
                for block in resp.content:
                    if block.type != "tool_use":
                        continue
                    if tool_calls >= max_tool_calls:
                        results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                        "content": "tool call limit reached; answer with what you have"})
                        continue
                    tool_calls += 1
                    print(f"[tool {tool_calls}] {block.name} {block.input}", file=sys.stderr)
                    try:
                        r = await session.call_tool(block.name, block.input)
                        body = "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")
                        results.append({"type": "tool_result", "tool_use_id": block.id,
                                        "is_error": bool(r.is_error), "content": body[:TOOL_RESULT_MAX_CHARS]})
                    except Exception as e:  # MCP transport failure: report it to the model
                        results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                        "content": f"tool failed: {type(e).__name__}"})
                messages.append({"role": "user", "content": results})
            else:
                outcome = "limit: max API calls reached"

    peak_self = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    peak_child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024
    summary = log.record_summary(outcome, tool_calls, peak_rss_mb_agent=peak_self, peak_rss_mb_mcp=peak_child)

    print(answer or "(답변 없음)")
    print(f"\n--- run {run_id}: {outcome} | API {summary['api_calls']}/{max_api_calls}, "
          f"tools {tool_calls}/{max_tool_calls} | tokens in {summary['input_tokens']} "
          f"out {summary['output_tokens']} cache_r {summary['cache_read_input_tokens']} "
          f"cache_w {summary['cache_creation_input_tokens']} | peak RSS agent {peak_self}MB, "
          f"mcp {peak_child}MB | log {LOG_PATH.relative_to(REPO_ROOT)}", file=sys.stderr)
    return 0 if outcome == "done" else 1


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or DEFAULT_QUESTION
    sys.exit(asyncio.run(main(q)))
