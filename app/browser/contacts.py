"""Deterministic browser automation for creating an EspoCRM contact.

The LLM never reaches this module directly. It's called by the tool layer
with already-validated values, and it returns a structured `ContactResult`
whose success is decided by `verify_contact_exists`, never by "Save was clicked".
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Callable, Literal

from playwright.async_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeoutError

from app.agent.models import ContactDraft, ContactResult, DuplicateMatch
from app.browser import selectors as sel
from app.browser.verification import verify_contact_exists
from app.errors import BrowserNavigationError, CRMSaveError, CRMValidationError
from app.logging_setup import log_event, timed

log = logging.getLogger("crm.browser")

StepCallback = Callable[[str, str, str | None], None]  # (step, status, detail)
# Called right before Save. Returns None to proceed (and locks the workflow),
# or a newer draft that must be applied to the form first.
BeforeSave = Callable[[ContactDraft], ContactDraft | None]
Guard = Callable[[], None]  # raises WorkflowCancelled

MAX_RESYNC_ROUNDS = 5


def _noop_step(step: str, status: str, detail: str | None = None) -> None:
    pass


@dataclass
class SaveOutcome:
    kind: Literal["saved", "duplicate", "invalid", "timeout"]
    record_id: str | None = None
    errors: list[str] = field(default_factory=list)
    duplicates: list[DuplicateMatch] = field(default_factory=list)


class ContactsPage:
    """Page object for the Contacts screens. One method per user-visible action."""

    def __init__(self, page: Page, on_step: StepCallback = _noop_step):
        self.page = page
        self.step = on_step

    async def open_create_form(self) -> None:
        page = self.page
        self.step("open_contacts", "active", None)
        with timed(log, "open_contacts"):
            nav = page.locator(sel.NAV_CONTACTS)
            if await nav.is_visible():
                await nav.click()
            else:  # nav item collapsed into the "more" menu on narrow windows
                await page.goto(page.url.split("#")[0] + sel.CONTACTS_HASH)
            await self._accept_discard_dialog()
            create = page.locator(sel.CREATE_CONTACT_BUTTON)
            try:
                await create.wait_for(state="visible")
            except PlaywrightTimeoutError as exc:
                raise BrowserNavigationError("Contacts list did not show a Create button") from exc
        self.step("open_contacts", "done", None)

        self.step("open_form", "active", None)
        with timed(log, "open_create_form"):
            await create.click()
            try:
                await page.locator(sel.FIELD_FIRST_NAME).wait_for(state="visible")
            except PlaywrightTimeoutError as exc:
                raise BrowserNavigationError("Create Contact form did not open") from exc
        self.step("open_form", "done", None)

    async def _accept_discard_dialog(self) -> None:
        """Leaving a half-filled form can prompt 'discard changes?'. We accept it."""
        confirm = self.page.locator(sel.CONFIRM_MODAL_BUTTON)
        try:
            await confirm.wait_for(state="visible", timeout=600)
            await confirm.click()
        except PlaywrightTimeoutError:
            pass

    async def fill(self, draft: ContactDraft, only: set[str] | None = None, guard: Guard | None = None) -> None:
        for name, selector in sel.FORM_FIELDS.items():
            if only is not None and name not in only:
                continue
            if guard:
                guard()
            value = getattr(draft, name) or ""
            await self.page.locator(selector).first.fill(value)
            log_event(log, action="fill_field", field=name)

    async def read_form(self) -> dict[str, str]:
        return {
            name: (await self.page.locator(selector).first.input_value()).strip()
            for name, selector in sel.FORM_FIELDS.items()
        }

    async def assert_form_matches(self, draft: ContactDraft) -> None:
        """Pre-save check: what's in the DOM must equal the intended values."""
        form = await self.read_form()
        expected = {k: (getattr(draft, k) or "") for k in sel.FORM_FIELDS}
        diff = [k for k in expected if form[k] != expected[k]]
        if diff:
            # One repair attempt (e.g. an autocomplete widget swallowed a keystroke).
            await self.fill(draft, only=set(diff))
            form = await self.read_form()
            diff = [k for k in expected if form[k] != expected[k]]
        if diff:
            raise CRMValidationError(
                f"Form fields do not match intended values: {diff}",
                "The form didn't accept the values I entered.",
            )

    async def click_save(self) -> SaveOutcome:
        await self.page.locator(sel.SAVE_BUTTON).click()
        return await self._wait_for_save_outcome()

    async def confirm_duplicate(self) -> SaveOutcome:
        await self.page.locator(sel.DUPLICATE_MODAL_CREATE).click()
        return await self._wait_for_save_outcome()

    async def dismiss_duplicate_and_discard(self) -> None:
        await _ignore_errors(self.page.locator(sel.DUPLICATE_MODAL_CANCEL).click())
        await self.discard_form()

    async def discard_form(self) -> None:
        """Leave the create form without saving (used on cancel / duplicate)."""
        cancel = self.page.locator(sel.CANCEL_BUTTON)
        if await _is_visible(cancel):
            await _ignore_errors(cancel.click())
            await self._accept_discard_dialog()

    async def _wait_for_save_outcome(self, timeout_s: float = 20.0) -> SaveOutcome:
        page = self.page
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            match = sel.CONTACT_VIEW_URL.search(page.url)
            if match:
                return SaveOutcome("saved", record_id=match.group(1))
            if await _is_visible(page.locator(sel.DUPLICATE_MODAL)):
                return SaveOutcome("duplicate", duplicates=await self._read_duplicates())
            errors = await _visible_texts(page, sel.VALIDATION_POPOVER)
            if errors:
                return SaveOutcome("invalid", errors=errors)
            await asyncio.sleep(0.2)
        return SaveOutcome("timeout", errors=await _visible_texts(page, sel.NOTIFICATION))

    async def _read_duplicates(self) -> list[DuplicateMatch]:
        rows = self.page.locator(sel.DUPLICATE_MODAL_ROWS)
        matches = []
        for i in range(min(await rows.count(), 5)):
            row = rows.nth(i)
            link = row.locator('a[href*="#Contact/view/"]').first
            href = await link.get_attribute("href") if await link.count() else None
            record_id = href.rsplit("/", 1)[-1] if href else None
            name = (await row.locator("td").first.inner_text()).strip()
            matches.append(DuplicateMatch(record_id=record_id, name=name))
        return matches


async def create_contact(
    page: Page,
    first_name: str,
    last_name: str,
    email: str,
    *,
    allow_duplicate: bool = False,
    before_save: BeforeSave | None = None,
    guard: Guard | None = None,
    on_step: StepCallback = _noop_step,
    review_seconds: float = 0.0,
) -> ContactResult:
    """Create a contact through the UI and verify it independently.

    `before_save` lets the caller inject corrections that arrived while the form
    was being filled (interruption scenario B). `guard` lets it abort before
    Save (cancellation). Neither is needed for a plain one-shot call.
    """
    draft = ContactDraft(first_name=first_name, last_name=last_name, email=email)
    contacts = ContactsPage(page, on_step)

    await contacts.open_create_form()

    on_step("fill_form", "active", None)
    with timed(log, "fill_form"):
        await contacts.fill(draft, guard=guard)
        await contacts.assert_form_matches(draft)
    on_step("fill_form", "done", None)

    # --- pre-save review window + correction sync -----------------------------
    on_step("review", "active", None)
    for _ in range(MAX_RESYNC_ROUNDS):
        if review_seconds:
            await asyncio.sleep(review_seconds)
        if guard:
            guard()
        newer = before_save(draft) if before_save else None
        if newer is None:
            break
        changed = {k for k in sel.FORM_FIELDS if getattr(newer, k) != getattr(draft, k)}
        log_event(log, action="resync_form", fields=",".join(sorted(changed)))
        on_step("review", "active", "Applying your correction")
        draft = newer
        await contacts.fill(draft, only=changed, guard=guard)
        await contacts.assert_form_matches(draft)
    else:
        raise CRMValidationError("Draft kept changing during save", "The details kept changing, so I didn't save.")
    on_step("review", "done", None)

    # --- point of no return ---------------------------------------------------
    on_step("save", "active", None)
    with timed(log, "save"):
        outcome = await contacts.click_save()
        if outcome.kind == "duplicate" and allow_duplicate:
            log_event(log, action="save", duplicate="confirmed_by_user")
            outcome = await contacts.confirm_duplicate()

    base = {"first_name": draft.first_name, "last_name": draft.last_name, "email": draft.email}

    if outcome.kind == "duplicate":
        await contacts.dismiss_duplicate_and_discard()
        on_step("save", "warning", "Possible duplicate. Nothing saved")
        return ContactResult(outcome="duplicate_found", duplicates=outcome.duplicates, **base)
    if outcome.kind == "invalid":
        on_step("save", "error", "; ".join(outcome.errors))
        return ContactResult(outcome="validation_error", error="; ".join(outcome.errors), **base)
    if outcome.kind == "timeout" or outcome.record_id is None:
        on_step("save", "error", "No confirmation from EspoCRM")
        raise CRMSaveError(f"Save did not reach a record view: {outcome.errors or 'timeout'}")
    on_step("save", "done", None)

    # --- independent verification -------------------------------------------
    on_step("verify", "active", None)
    with timed(log, "verify", record_id=outcome.record_id) as extra:
        verification = await verify_contact_exists(
            page, draft.first_name or "", draft.last_name or "", str(draft.email), record_id=outcome.record_id
        )
        extra["verified"] = verification.verified
    log_event(
        log,
        action="verification",
        result="success" if verification.verified else "mismatch",
        record_id=verification.record_id,
        mismatches=",".join(verification.mismatches) or "none",
    )
    record_url = page.url.split("#")[0].split("?")[0] + f"#Contact/view/{outcome.record_id}"
    if not verification.verified:
        on_step("verify", "error", "; ".join(verification.mismatches) or "Record not found")
        return ContactResult(
            outcome="verification_failed",
            record_id=outcome.record_id,
            record_url=record_url,
            error="; ".join(verification.mismatches) or "Record not found after save",
            verification=verification,
            **base,
        )
    on_step("verify", "done", None)
    return ContactResult(
        outcome="created_and_verified",
        record_id=outcome.record_id,
        record_url=record_url,
        verification=verification,
        **base,
    )


async def _is_visible(locator) -> bool:
    try:
        return await locator.first.is_visible()
    except PlaywrightError:
        return False


async def _visible_texts(page: Page, selector: str) -> list[str]:
    texts = []
    loc = page.locator(selector)
    for i in range(await loc.count()):
        item = loc.nth(i)
        if await _is_visible(item):
            text = (await item.inner_text()).strip()
            if text:
                texts.append(text)
    return texts


async def _ignore_errors(awaitable) -> None:
    try:
        await awaitable
    except PlaywrightError:
        pass
