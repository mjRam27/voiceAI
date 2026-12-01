"""Text mode: the same CRMAgent, tools and state machine as voice, typed instead of spoken.

Runs a LiveKit AgentSession with no room and no audio, so there's no
separate logic to drift out of sync with the voice path.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from livekit.agents import AgentSession
from livekit.agents.llm import ChatMessage

from app.agent.conversation import build_conversation
from app.agent.voice_agent import build_llm
from app.config import Settings

log = logging.getLogger("crm.text")

STEP_LABELS = {
    "open_contacts": "Opening Contacts",
    "open_form": "Opening the create form",
    "fill_form": "Filling the form",
    "review": "Last check before Save",
    "save": "Clicking Save",
    "verify": "Verifying the stored record",
}


def _print_event(kind: str, payload: dict[str, Any]) -> None:
    if kind == "ui":
        detail = payload.get("screen") or payload.get("target") or payload.get("query") or payload.get("options") or ""
        print(f"   [screen] {payload['action']} {detail}", flush=True)
    elif kind == "step" and payload.get("status") in ("active", "done", "error", "warning"):
        mark = {"active": "..", "done": "ok", "error": "!!", "warning": "!?"}[payload["status"]]
        detail = f" ({payload['detail']})" if payload.get("detail") else ""
        print(f"   [browser {mark}] {STEP_LABELS.get(payload['step'], payload['step'])}{detail}", flush=True)
    elif kind == "state":
        state = payload["state"]
        d = state["draft"]
        print(f"   [state] {state['status']:<10} first={d['first_name']} last={d['last_name']} "
              f"email={d['email']}", flush=True)


async def run_text_mode(settings: Settings, llm: Any | None = None, lines: list[str] | None = None) -> None:
    """Interactive loop. `llm` and `lines` let tests inject a scripted model/input."""
    convo = build_conversation(settings, "text-mode", _print_event)
    browser, toolkit = convo.browser, convo.toolkit

    # No audio in text mode: no VAD, no turn detector.
    session = AgentSession(llm=llm or build_llm(settings), vad=None, turn_handling={"turn_detection": None})

    def on_item(ev: Any) -> None:
        item = ev.item
        if isinstance(item, ChatMessage) and item.role == "assistant" and item.text_content:
            print(f"agent> {item.text_content}", flush=True)

    session.on("conversation_item_added", on_item)

    def announce(result: Any, payload: dict[str, Any]) -> None:
        session.generate_reply(instructions=f"Tell the user, in one short sentence: {payload['say']}")

    toolkit.on_unclaimed_result = announce

    print("Text mode. Type to talk to the agent; 'quit' to exit. The browser opens on first use.\n")
    await session.start(convo.agent)
    try:
        warm = asyncio.create_task(browser.ensure_logged_in())
        source = iter(lines) if lines is not None else None
        while True:
            if source is not None:
                text = next(source, None)
                if text is None:
                    break
                print(f"you> {text}")
            else:
                text = await asyncio.to_thread(_read_line)
            if text is None or text.strip().lower() in {"quit", "exit"}:
                break
            if not text.strip():
                continue
            await session.run(user_input=text)
            # Give a released (async) tool time to deliver its deferred reply.
            while toolkit.commit_in_progress:
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.3)
        if not warm.done():
            warm.cancel()
    finally:
        await session.aclose()
        await browser.close()


def _read_line() -> str | None:
    try:
        return input("you> ")
    except EOFError:
        return None


if __name__ == "__main__":  # pragma: no cover
    from app.config import get_settings
    asyncio.run(run_text_mode(get_settings()))
    sys.exit(0)
