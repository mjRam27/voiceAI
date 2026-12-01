"""Browser integration tests against the real EspoCRM demo.

They need network access and a Chromium install (`playwright install chromium`).
Skip them with:  pytest -m "not integration"
Records are created with a unique `CedricDemo_<timestamp>` last name and
deleted afterwards (set KEEP_TEST_CONTACTS=1 to keep them for inspection).
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid

import pytest

from app.agent.models import WorkflowStatus
from app.agent.state import ContactWorkflow
from app.browser.contacts import create_contact
from app.browser.session import BrowserSession
from app.browser.verification import _api_base, search_contacts_by_email, verify_contact_exists
from app.config import get_settings
from app.tools.crm_tools import CRMToolkit

pytestmark = pytest.mark.integration


def _unique() -> tuple[str, str]:
    tag = f"{int(time.time())}{uuid.uuid4().hex[:4]}"
    return f"CedricDemo_{tag}", f"cedric.demo.{tag}@example.com"


@pytest.fixture
async def session():
    settings = get_settings().model_copy(update={"headless": True})
    s = BrowserSession(settings, headless=True)
    await s.start()
    created: list[str] = []
    s.created_ids = created  # type: ignore[attr-defined]
    yield s
    if created and os.getenv("KEEP_TEST_CONTACTS") != "1":
        page = await s.page()
        for record_id in created:
            await page.context.request.delete(_api_base(page) + f"Contact/{record_id}")
    await s.close()


async def test_create_contact_end_to_end(session):
    last, email = _unique()
    page = await session.page()
    result = await create_contact(page, "Ada", last, email)
    if result.record_id:
        session.created_ids.append(result.record_id)

    assert result.success, result.error
    assert result.verification and result.verification.ui_checked
    # Re-verify from scratch on a fresh list page, by search only.
    await page.goto(page.url.split("#")[0] + "#Contact")
    again = await verify_contact_exists(page, "Ada", last, email)
    assert again.verified and again.record_id == result.record_id


async def test_correction_while_form_is_open_saves_corrected_name(session):
    last, email = _unique()
    workflow = ContactWorkflow()
    toolkit = CRMToolkit(session, workflow, review_seconds=2.5)
    toolkit.start_contact_draft(first_name="John", last_name=last + "_Smith", email=email)

    commit = asyncio.create_task(toolkit.commit_contact_creation())
    steps: list[str] = []
    workflow.subscribe(lambda kind, p: steps.append(p.get("step", "")) if kind == "step" else None)
    while "review" not in steps:  # form is filled, Save not yet clicked
        await asyncio.sleep(0.1)
    assert toolkit.set_contact_details(last_name=last + "_Smyth")["ok"]

    result = await commit
    if result.get("record_id"):
        session.created_ids.append(result["record_id"])
    assert result["ok"], result
    assert workflow.status is WorkflowStatus.COMPLETED
    page = await session.page()
    stored = await search_contacts_by_email(page, email)
    assert [c["lastName"] for c in stored] == [last + "_Smyth"]


async def test_cancel_while_form_is_open_creates_nothing(session):
    last, email = _unique()
    workflow = ContactWorkflow()
    toolkit = CRMToolkit(session, workflow, review_seconds=2.5)
    toolkit.start_contact_draft(first_name="Alice", last_name=last, email=email)

    commit = asyncio.create_task(toolkit.commit_contact_creation())
    while workflow.status is not WorkflowStatus.EXECUTING:
        await asyncio.sleep(0.1)
    await asyncio.sleep(1.0)
    assert toolkit.cancel_contact_creation()["ok"]

    result = await commit
    assert result["outcome"] == "cancelled"
    page = await session.page()
    assert await search_contacts_by_email(page, email) == []


async def test_duplicate_requires_confirmation_then_creates(session):
    last, email = _unique()
    page = await session.page()
    first = await create_contact(page, "Dup", last, email)
    assert first.success
    session.created_ids.append(first.record_id)

    workflow = ContactWorkflow()
    toolkit = CRMToolkit(session, workflow, review_seconds=0)
    toolkit.start_contact_draft(first_name="Dup", last_name=last, email=email)
    blocked = await toolkit.commit_contact_creation()
    assert blocked["outcome"] == "duplicate_found", blocked
    assert len(await search_contacts_by_email(page, email)) == 1  # nothing new saved

    forced = await toolkit.commit_contact_creation(allow_duplicate=True)
    assert forced["ok"], forced
    session.created_ids.append(forced["record_id"])
    assert forced["record_id"] != first.record_id
    assert len(await search_contacts_by_email(page, email)) == 2


async def test_unreachable_crm_fails_cleanly():
    settings = get_settings().model_copy(update={"espocrm_url": "http://127.0.0.1:9/", "headless": True,
                                                  "action_timeout_ms": 3000})
    s = BrowserSession(settings, headless=True)
    toolkit = CRMToolkit(s, review_seconds=0)
    toolkit.start_contact_draft(first_name="John", last_name="Smyth", email="john@example.com")
    try:
        result = await toolkit.commit_contact_creation()
    finally:
        await s.close()
    assert result["ok"] is False and result["outcome"] == "failed"
    assert "couldn't reach EspoCRM" in result["say"]
