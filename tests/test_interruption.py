"""Corrections and cancellation at each stage of the workflow."""

import asyncio

from app.agent.models import WorkflowStatus


async def test_correction_before_execution_only_submits_corrected_data(toolkit, fake_crm):
    toolkit.start_contact_draft(first_name="John", last_name="Smith", email="john@example.com")
    toolkit.set_contact_details(last_name="Smyth")
    result = await toolkit.commit_contact_creation()
    assert result["ok"] is True
    assert [(d.first_name, d.last_name, d.email) for d in fake_crm.saved] == [("John", "Smyth", "john@example.com")]


async def test_correction_while_form_is_being_filled_is_applied_before_save(toolkit, fake_crm, workflow):
    toolkit.start_contact_draft(first_name="John", last_name="Smith", email="john@example.com")
    fake_crm.release.clear()  # hold the "browser" with the form open

    commit = asyncio.create_task(toolkit.commit_contact_creation())
    await fake_crm.form_open.wait()
    assert workflow.status is WorkflowStatus.EXECUTING

    update = toolkit.set_contact_details(last_name="Smyth")  # user interrupts mid-fill
    assert update["ok"] is True
    fake_crm.release.set()

    result = await commit
    assert result["ok"] is True
    assert len(fake_crm.saved) == 1
    assert fake_crm.saved[0].last_name == "Smyth"
    assert "Smyth" in result["say"] and "Smith" not in result["say"]


async def test_cancel_before_commit_never_reaches_browser(toolkit, fake_crm, workflow):
    toolkit.start_contact_draft(first_name="Alice", last_name="Jones", email="alice@example.com")
    cancel = toolkit.cancel_contact_creation()
    assert cancel["ok"] is True
    result = await toolkit.commit_contact_creation()
    assert result["ok"] is False
    assert fake_crm.calls == 0
    assert fake_crm.saved == []
    assert workflow.status is WorkflowStatus.CANCELLED


async def test_cancel_while_form_open_never_clicks_save(toolkit, fake_crm, workflow):
    toolkit.start_contact_draft(first_name="Alice", last_name="Jones", email="alice@example.com")
    fake_crm.release.clear()
    commit = asyncio.create_task(toolkit.commit_contact_creation())
    await fake_crm.form_open.wait()

    assert toolkit.cancel_contact_creation()["ok"] is True
    fake_crm.release.set()

    result = await commit
    assert result["outcome"] == "cancelled"
    assert fake_crm.saved == []
    assert workflow.status is WorkflowStatus.CANCELLED


async def test_interrupted_voice_turn_does_not_abort_browser_task(toolkit, fake_crm, workflow):
    """LiveKit cancels a tool call when the user barges in. The commit must
    still finish safely and its result must be announced afterwards."""
    announced = []
    toolkit.on_unclaimed_result = lambda result, payload: announced.append(payload)
    toolkit.start_contact_draft(first_name="John", last_name="Smith", email="john@example.com")
    fake_crm.release.clear()

    call = asyncio.create_task(toolkit.commit_contact_creation())
    await fake_crm.form_open.wait()
    call.cancel()  # the speech turn was interrupted
    await asyncio.sleep(0)
    toolkit.set_contact_details(last_name="Smyth")  # ...because the user corrected it
    fake_crm.release.set()

    await toolkit._commit_task
    await asyncio.sleep(0)
    assert workflow.status is WorkflowStatus.COMPLETED
    assert fake_crm.saved[0].last_name == "Smyth"
    assert announced and announced[0]["ok"] is True


async def test_second_commit_call_joins_the_running_one(toolkit, fake_crm):
    toolkit.start_contact_draft(first_name="John", last_name="Smith", email="john@example.com")
    fake_crm.release.clear()
    first = asyncio.create_task(toolkit.commit_contact_creation())
    await fake_crm.form_open.wait()
    second = asyncio.create_task(toolkit.commit_contact_creation())
    await asyncio.sleep(0)
    fake_crm.release.set()
    assert (await first)["ok"] and (await second)["ok"]
    assert fake_crm.calls == 1 and len(fake_crm.saved) == 1


async def test_browser_opens_only_when_a_contact_is_started(workflow, fake_crm):
    """Tours never launch the EspoCRM browser; starting a contact warms it up in the background."""
    from tests.conftest import FakeBrowser
    from app.tools.crm_tools import CRMToolkit

    browser = FakeBrowser()
    toolkit = CRMToolkit(browser, workflow, review_seconds=0, create_fn=fake_crm)
    await toolkit.get_contact_workflow_state()
    assert browser.warm_ups == 0
    toolkit.start_contact_draft(first_name="John", last_name="Smith")
    assert browser.warm_ups == 1


async def test_commit_refuses_incomplete_draft(toolkit, fake_crm):
    toolkit.start_contact_draft(first_name="John", last_name="Smith")
    result = await toolkit.commit_contact_creation()
    assert result["ok"] is False and result["missing_fields"] == ["email"]
    assert fake_crm.calls == 0
