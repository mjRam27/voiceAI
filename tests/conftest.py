from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.agent.models import ContactDraft, ContactResult, ContactVerificationResult
from app.agent.state import ContactWorkflow
from app.tools.crm_tools import CRMToolkit


class FakeBrowser:
    """Stands in for BrowserSession in unit tests. No real browser."""

    def __init__(self) -> None:
        self.logins = 0
        self.warm_ups = 0

    def warm_up(self) -> None:
        self.warm_ups += 1

    async def page(self) -> Any:
        return object()

    async def ensure_logged_in(self) -> None:
        self.logins += 1

    async def describe(self) -> dict[str, Any]:
        return {"url": "fake://espocrm", "title": "Fake"}


class FakeCRM:
    """Mimics app.browser.contacts.create_contact's contract, recording what
    reached the 'Save' step. `pause` lets a test act while the form is open."""

    def __init__(self, *, verified: bool = True, duplicate_first: bool = False, raise_exc: Exception | None = None):
        self.verified = verified
        self.duplicate_first = duplicate_first
        self.raise_exc = raise_exc
        self.saved: list[ContactDraft] = []
        self.form_open = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.calls = 0

    async def __call__(self, page, first_name, last_name, email, *, allow_duplicate=False,
                       before_save=None, guard=None, on_step=None, review_seconds=0.0) -> ContactResult:
        self.calls += 1
        if self.raise_exc:
            raise self.raise_exc
        draft = ContactDraft(first_name=first_name, last_name=last_name, email=email)
        # "fill the form"
        if guard:
            guard()
        self.form_open.set()
        await self.release.wait()
        # same resync loop as the real implementation
        while True:
            if guard:
                guard()
            newer = before_save(draft) if before_save else None
            if newer is None:
                break
            draft = newer
        if on_step:
            on_step("save", "active", None)
        if self.duplicate_first and not allow_duplicate:
            return ContactResult(outcome="duplicate_found", first_name=draft.first_name, last_name=draft.last_name,
                                 email=str(draft.email))
        self.saved.append(draft)
        if on_step:
            on_step("verify", "active", None)
        verification = ContactVerificationResult(
            exists=True, name_matches=self.verified, email_matches=True, record_id="abc123",
            mismatches=[] if self.verified else ["stored name differs"],
        )
        return ContactResult(
            outcome="created_and_verified" if self.verified else "verification_failed",
            first_name=draft.first_name, last_name=draft.last_name, email=str(draft.email),
            record_id="abc123", verification=verification,
        )


@pytest.fixture(autouse=True)
def temp_store(tmp_path):
    """Every test gets its own empty database (never the real data/app.db)."""
    from app.storage import Store, set_store

    from app.runtime import limiter

    limiter.reset()
    db = Store(tmp_path / "test.db", free_seconds=600, admins=("admin@example.com",), secret="test-secret")
    set_store(db)
    yield db
    set_store(None)


@pytest.fixture
def workflow() -> ContactWorkflow:
    return ContactWorkflow()


@pytest.fixture
def fake_crm() -> FakeCRM:
    return FakeCRM()


@pytest.fixture
def toolkit(workflow: ContactWorkflow, fake_crm: FakeCRM) -> CRMToolkit:
    return CRMToolkit(FakeBrowser(), workflow, review_seconds=0, create_fn=fake_crm)
