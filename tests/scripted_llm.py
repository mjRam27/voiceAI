"""A deterministic stand-in for the LLM, for offline tests of the LiveKit agent
loop. It maps a few phrasings to tool calls and turns tool results into
replies. It is a test double only, not a fallback for the real model."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from livekit.agents import llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def policy(items: list[Any]) -> str | tuple[str, dict[str, Any]]:
    if not items:
        return "Hi, I'm Manoj's voice agent."
    last = items[-1]
    if last.type == "function_call_output":
        try:
            out = json.loads(last.output)
        except (json.JSONDecodeError, TypeError):
            return "Creating it now."  # ctx.update() progress placeholder
        if "say" in out:
            return out["say"]
        if "screen" in out and "facts" in out:
            return f"This is the {out['screen']} screen."
        if out.get("missing_fields"):
            return f"What's the {out['missing_fields'][0].replace('_', ' ')}?"
        if out.get("status") == "ready":
            d = out["draft"]
            return f"{d['first_name']} {d['last_name']}, {d['email']}. Shall I create it?"
        return "Okay."

    text = (last.text_content or "") if last.type == "message" else ""
    lower = text.lower()
    email = EMAIL.search(text)
    if m := re.search(r"show me the (\w+)", lower):
        return ("show_screen", {"screen": m.group(1)})
    if "cancel" in lower or "don't create" in lower:
        return ("cancel_contact_creation", {})
    if m := re.search(r"contact (?:for|called) (\w+) (\w+)", text, re.I):
        args = {"first_name": m.group(1), "last_name": m.group(2)}
        if email:
            args["email"] = email.group(0)
        return ("start_contact_draft", args)
    if m := re.search(r"change \w+ to (\w+)|last name (?:is|to) (\w+)", text, re.I):
        return ("set_contact_details", {"last_name": m.group(1) or m.group(2)})
    if email:
        return ("set_contact_details", {"email": email.group(0)})
    if lower.startswith(("yes", "go ahead", "create it")):
        return ("commit_contact_creation", {})
    if "deal" in lower or "opportunit" in lower:
        return "This prototype can only create contacts for now."
    return "Sorry, could you repeat that?"


class ScriptedLLM(llm.LLM):
    @property
    def model(self) -> str:
        return "scripted"

    def chat(self, *, chat_ctx: llm.ChatContext, tools: list[Any] | None = None,
             conn_options=DEFAULT_API_CONNECT_OPTIONS, **_: Any) -> "ScriptedStream":
        return ScriptedStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class ScriptedStream(llm.LLMStream):
    async def _run(self) -> None:
        items = [i for i in self._chat_ctx.items if i.type in ("message", "function_call_output")
                 and getattr(i, "role", "user") != "system"]
        decision = policy(items)
        chunk_id = uuid.uuid4().hex
        if isinstance(decision, tuple):
            name, args = decision
            delta = llm.ChoiceDelta(role="assistant", tool_calls=[
                llm.FunctionToolCall(name=name, arguments=json.dumps(args), call_id=f"call_{chunk_id[:8]}")
            ])
        else:
            delta = llm.ChoiceDelta(role="assistant", content=decision)
        self._event_ch.send_nowait(llm.ChatChunk(id=chunk_id, delta=delta))
