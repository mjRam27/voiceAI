"""Success must be derived from independent verification, never assumed."""

from typing import Any

import pytest

from app.agent.models import ContactResult, ContactVerificationResult, WorkflowStatus
from app.browser.verification import verify_contact_exists
from app.errors import CRMSaveError
from app.tools.crm_tools import CRMToolkit
from tests.conftest import FakeBrowser, FakeCRM


def test_result_without_verification_is_not_success():
    result = ContactResult(outcome="created_and_verified", first_name="J", last_name="S", email="j@example.com")
    assert result.success is False


@pytest.mark.parametrize(
    "exists,name_ok,email_ok", [(False, True, True), (True, False, True), (True, True, False)]
)
def test_any_failed_check_means_not_verified(exists, name_ok, email_ok):
    v = ContactVerificationResult(exists=exists, name_matches=name_ok, email_matches=email_ok)
    result = ContactResult(outcome="created_and_verified", first_name="J", last_name="S",
                           email="j@example.com", verification=v)
    assert v.verified is False and result.success is False


async def test_toolkit_reports_failure_when_verification_fails(workflow):
    crm = FakeCRM(verified=False)
    toolkit = CRMToolkit(FakeBrowser(), workflow, review_seconds=0, create_fn=crm)
    toolkit.start_contact_draft(first_name="John", last_name="Smyth", email="john@example.com")
    result = await toolkit.commit_contact_creation()
    assert result["ok"] is False
    assert result["outcome"] == "verification_failed"
    assert "couldn't verify" in result["say"]
    assert "Done" not in result["say"]
    assert workflow.status is WorkflowStatus.FAILED


async def test_save_error_is_reported_without_stack_trace(workflow):
    crm = FakeCRM(raise_exc=CRMSaveError("Save did not reach a record view: timeout"))
    toolkit = CRMToolkit(FakeBrowser(), workflow, review_seconds=0, create_fn=crm)
    toolkit.start_contact_draft(first_name="John", last_name="Smyth", email="john@example.com")
    result = await toolkit.commit_contact_creation()
    assert result["ok"] is False and result["outcome"] == "failed"
    assert "Traceback" not in result["say"] and "timeout" not in result["say"]
    assert workflow.status is WorkflowStatus.FAILED
    # The user can fix details and retry after a failure.
    assert toolkit.set_contact_details(email="john.smyth@example.com")["status"] == "ready"


async def test_duplicate_is_not_created_without_confirmation(workflow):
    crm = FakeCRM(duplicate_first=True)
    toolkit = CRMToolkit(FakeBrowser(), workflow, review_seconds=0, create_fn=crm)
    toolkit.start_contact_draft(first_name="John", last_name="Smith", email="john@example.com")
    first = await toolkit.commit_contact_creation()
    assert first["outcome"] == "duplicate_found" and crm.saved == []
    assert workflow.status is WorkflowStatus.READY
    second = await toolkit.commit_contact_creation(allow_duplicate=True)
    assert second["ok"] is True and len(crm.saved) == 1


# --- verify_contact_exists against a fake EspoCRM API ------------------------

class _Resp:
    def __init__(self, status: int, body: Any):
        self.status, self._body = status, body
        self.ok = 200 <= status < 300

    async def json(self):
        return self._body


class _Request:
    def __init__(self, records: dict[str, dict]):
        self.records = records

    async def get(self, url: str, params=None, headers=None):
        if url.endswith("/Contact") and params:
            email = params["where[0][value]"]
            hits = [r for r in self.records.values() if r["emailAddress"].lower() == email.lower()]
            return _Resp(200, {"list": hits})
        record_id = url.rsplit("/", 1)[-1]
        return _Resp(200, self.records[record_id]) if record_id in self.records else _Resp(404, None)


class _FakePage:
    def __init__(self, records):
        self.url = "https://crm.example/#Contact"  # not on the detail view -> UI check skipped
        self.context = type("Ctx", (), {"request": _Request(records)})()


RECORD = {"id": "r1", "firstName": "John", "lastName": "Smyth", "emailAddress": "john@example.com"}


async def test_verify_matches_stored_record():
    result = await verify_contact_exists(_FakePage({"r1": RECORD}), "John", "Smyth", "john@example.com", "r1")
    assert result.verified and result.record_id == "r1"


async def test_verify_detects_name_mismatch():
    result = await verify_contact_exists(_FakePage({"r1": RECORD}), "John", "Smith", "john@example.com", "r1")
    assert result.exists and not result.name_matches and not result.verified


async def test_verify_detects_missing_record():
    result = await verify_contact_exists(_FakePage({}), "John", "Smyth", "john@example.com", "r1")
    assert not result.exists and not result.verified


async def test_verify_finds_record_by_search_when_id_unknown():
    result = await verify_contact_exists(_FakePage({"r1": RECORD}), "John", "Smyth", "john@example.com")
    assert result.verified and result.record_id == "r1"
