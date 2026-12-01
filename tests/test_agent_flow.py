"""The real LiveKit AgentSession + CRMAgent tools, driven by a scripted LLM
and a fake browser. Checks the tool wiring and the "no premature success" rule
through the actual agent loop that the voice mode uses."""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest
from livekit.agents import AgentSession
from livekit.agents.llm import ChatMessage

from app.agent.voice_agent import CRMAgent
from app.browser.session import BrowserSession
from app.browser.verification import _api_base, search_contacts_by_email
from app.config import get_settings
from app.tools.crm_tools import CRMToolkit
from tests.conftest import FakeBrowser, FakeCRM
from tests.scripted_llm import ScriptedLLM


async def _converse(toolkit: CRMToolkit, lines: list[str]) -> list[str]:
    said: list[str] = []
    session = AgentSession(llm=ScriptedLLM(), vad=None, turn_handling={"turn_detection": None})
    session.on("conversation_item_added", lambda ev: said.append(ev.item.text_content)
               if isinstance(ev.item, ChatMessage) and ev.item.role == "assistant" else None)
    await session.start(CRMAgent(toolkit))
    try:
        for line in lines:
            await session.run(user_input=line)
            while toolkit.commit_in_progress:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)  # let a deferred tool reply land
    finally:
        await session.aclose()
    return said


async def test_spec_conversation_creates_corrected_contact():
    crm = FakeCRM()
    toolkit = CRMToolkit(FakeBrowser(), review_seconds=0, create_fn=crm)
    said = await _converse(toolkit, [
        "Create a contact for John Smith.",
        "john@example.com",
        "Actually change Smith to Smyth.",
        "Yes, go ahead.",
    ])
    assert [(d.first_name, d.last_name, d.email) for d in crm.saved] == [("John", "Smyth", "john@example.com")]
    assert any("email" in s.lower() for s in said[:2]), said  # asked for the missing email
    final = [s for s in said if "verified" in s]
    assert final and "John Smyth" in final[-1] and "Smith" not in final[-1], said
    # Nothing claimed success before the verified result.
    first_done = next(i for i, s in enumerate(said) if "verified" in s)
    assert not any("done" in s.lower() or "created" in s.lower() for s in said[:first_done]), said


async def test_cancel_conversation_never_commits():
    crm = FakeCRM()
    toolkit = CRMToolkit(FakeBrowser(), review_seconds=0, create_fn=crm)
    said = await _converse(toolkit, [
        "Create a contact for Alice Jones with alice@example.com",
        "Actually cancel that.",
    ])
    assert crm.calls == 0 and crm.saved == []
    assert any("nothing was saved" in s.lower() for s in said), said


@pytest.mark.integration
async def test_spec_conversation_against_real_espocrm():
    """The assignment's success criterion, minus audio and the real LLM:
    agent loop -> typed tools -> Playwright -> live EspoCRM -> verification."""
    tag = f"{int(time.time())}{uuid.uuid4().hex[:4]}"
    smith, smyth, email = f"Smith{tag}", f"Smyth{tag}", f"john.{tag}@example.com"
    settings = get_settings().model_copy(update={"headless": True})
    browser = BrowserSession(settings, headless=True)
    toolkit = CRMToolkit(browser, review_seconds=0.5)
    try:
        said = await _converse(toolkit, [
            f"Create a contact for John {smith} with {email}",
            f"Actually change {smith} to {smyth}.",
            "Yes, go ahead.",
        ])
        page = await browser.page()
        stored = await search_contacts_by_email(page, email)
        assert [(c["firstName"], c["lastName"]) for c in stored] == [("John", smyth)], said
        assert f"verified that John {smyth} was saved with {email}" in said[-1], said
        for record in stored:  # keep the shared demo tidy
            await page.context.request.delete(_api_base(page) + f"Contact/{record['id']}")
    finally:
        await browser.close()


async def test_unsupported_request_is_declined():
    crm = FakeCRM()
    toolkit = CRMToolkit(FakeBrowser(), review_seconds=0, create_fn=crm)
    said = await _converse(toolkit, ["Move the Acme deal to closed won."])
    assert crm.calls == 0
    assert "only create contacts" in said[-1]
