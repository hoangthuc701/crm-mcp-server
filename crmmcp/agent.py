"""A minimal MCP host: an LLM with tool calling, connected to the CRM server over stdio.

This is what Claude Desktop or Claude Code do when you add the server to them,
reduced to a loop we can run in the eval with any OpenAI-compatible model.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass, field

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from . import llm, rules, store

MAX_STEPS = 10


def system_prompt() -> str:
    return f"""You are the CRM assistant of Maya Patel, a sales rep (user id {store.acting_user()}).
Today is {store.today().isoformat()}. Use the CRM tools to look things up and to make changes; never guess ids, amounts or dates.
{rules.RULES_TEXT}
If a request would break a rule, do not make the change; say why in one sentence.
If a name matches more than one record, ask which one before changing anything.
Keep replies short."""


def server_params(toolset: str, db_path: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable, args=["-m", "crmmcp.server"], cwd=str(store.ROOT),
        env={"CRM_DB": db_path, "CRM_TOOLSET": toolset, "CRM_USER": store.acting_user(),
             "CRM_TODAY": store.today().isoformat()},
    )


def openai_tools(mcp_tools) -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description or "",
                                              "parameters": t.input_schema}} for t in mcp_tools]


@dataclass
class Turn:
    reply: str
    steps: list[dict] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    latency_s: float = 0.0
    hit_step_limit: bool = False


async def run_conversation(turns: list[str], toolset: str, db_path: str,
                           settings: llm.Settings | None = None) -> list[Turn]:
    """Play the user's turns against a fresh server process; return what happened in each turn."""
    settings = settings or llm.Settings.from_env()
    out: list[Turn] = []
    async with Client(server_params(toolset, db_path), read_timeout_seconds=60) as client:
        tools = openai_tools((await client.list_tools()).tools)
        messages: list[dict] = [{"role": "system", "content": system_prompt()}]
        for text in turns:
            messages.append({"role": "user", "content": text})
            turn = Turn(reply="")
            t0 = time.perf_counter()
            for _ in range(MAX_STEPS):
                msg, tin, tout = await asyncio.to_thread(llm.chat, settings, messages, tools)
                turn.tokens_in += tin
                turn.tokens_out += tout
                calls = msg.get("tool_calls") or []
                messages.append({"role": "assistant", "content": msg.get("content") or "",
                                 **({"tool_calls": calls} if calls else {})})
                if not calls:
                    turn.reply = msg.get("content") or ""
                    break
                for c in calls:
                    name, raw = c["function"]["name"], c["function"].get("arguments") or "{}"
                    try:
                        args = json.loads(raw) if raw.strip() else {}
                        res = await client.call_tool(name, args)
                        text_out = "\n".join(getattr(x, "text", "") for x in res.content)
                        if res.is_error:
                            text_out = json.dumps({"error": text_out})
                    except Exception as e:  # bad JSON or a server-side exception goes back to the model
                        text_out = json.dumps({"error": f"{type(e).__name__}: {e}"})
                    turn.steps.append({"tool": name, "args": raw, "result": text_out[:2000]})
                    messages.append({"role": "tool", "tool_call_id": c["id"], "content": text_out})
            else:
                turn.hit_step_limit = True
                turn.reply = "Sorry, I could not finish that."
            turn.latency_s = time.perf_counter() - t0
            out.append(turn)
    return out
