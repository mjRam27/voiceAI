"""Independent verification that a contact really exists in EspoCRM.

Three separate sources must agree with the intended values:
  1. the saved record's detail page as rendered in the browser (what a user sees),
  2. a fresh server read of the record by id via EspoCRM's REST API, using the
     browser's authenticated session cookie (no DOM involved),
  3. a search of Contacts by email address that must return that same id.

Only (2) and (3) decide `exists`; the UI check is additional evidence. A
mismatch anywhere is reported, never silently ignored.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeoutError

from app.agent.models import ContactVerificationResult
from app.browser import selectors as sel

log = logging.getLogger("crm.verify")


def _api_base(page: Page) -> str:
    parts = urlsplit(page.url)
    path = parts.path if parts.path.endswith("/") else parts.path.rsplit("/", 1)[0] + "/"
    return f"{parts.scheme}://{parts.netloc}{path}api/v1/"


def _same_text(a: str | None, b: str | None) -> bool:
    return (a or "").strip() == (b or "").strip()


def _same_email(a: str | None, b: str | None) -> bool:
    return (a or "").strip().casefold() == (b or "").strip().casefold()


async def _api_get(page: Page, path: str, params: dict[str, Any] | None = None) -> tuple[int, Any]:
    response = await page.context.request.get(
        _api_base(page) + path, params=params, headers={"Accept": "application/json"}
    )
    if not response.ok:
        return response.status, None
    return response.status, await response.json()


async def fetch_contact(page: Page, record_id: str) -> dict[str, Any] | None:
    status, body = await _api_get(page, f"Contact/{record_id}")
    if status != 200 or not isinstance(body, dict) or body.get("deleted"):
        return None
    return body


async def search_contacts_by_email(page: Page, email: str) -> list[dict[str, Any]]:
    params = {
        "maxSize": 20,
        "select": "id,firstName,lastName,emailAddress",
        "where[0][type]": "equals",
        "where[0][attribute]": "emailAddress",
        "where[0][value]": email,
    }
    status, body = await _api_get(page, "Contact", params)
    if status != 200 or not isinstance(body, dict):
        return []
    return list(body.get("list") or [])


async def _read_detail_view(page: Page, record_id: str) -> tuple[str, str] | None:
    """Name and email as displayed on the record page, or None if not shown."""
    if f"#Contact/view/{record_id}" not in page.url:
        return None
    try:
        name_cell = page.locator(sel.DETAIL_NAME).first
        await name_cell.wait_for(state="visible", timeout=8000)
        name = (await name_cell.inner_text()).strip()
        email_cell = page.locator(sel.DETAIL_EMAIL).first
        email = (await email_cell.inner_text()).strip() if await email_cell.count() else ""
        return name, email
    except (PlaywrightTimeoutError, PlaywrightError):
        return None


async def verify_contact_exists(
    page: Page,
    first_name: str,
    last_name: str,
    email: str,
    record_id: str | None = None,
) -> ContactVerificationResult:
    mismatches: list[str] = []

    # Search first: it's both a cross-check and the way to find the id if unknown.
    try:
        found = await search_contacts_by_email(page, email)
    except PlaywrightError as exc:
        log.warning("search failed: %s", type(exc).__name__)
        found = []
    if record_id is None:
        candidates = [c for c in found if _same_text(c.get("firstName"), first_name) and _same_text(c.get("lastName"), last_name)]
        record_id = candidates[0]["id"] if candidates else None
    found_in_search = record_id is not None and any(c.get("id") == record_id for c in found)
    if not found_in_search:
        mismatches.append("record not found when searching contacts by email")

    record = None
    if record_id:
        try:
            record = await fetch_contact(page, record_id)
        except PlaywrightError as exc:
            log.warning("record fetch failed: %s", type(exc).__name__)
    if record is None:
        mismatches.append("record could not be read back from EspoCRM")
        return ContactVerificationResult(
            exists=False, name_matches=False, email_matches=False,
            record_id=record_id, found_in_search=found_in_search, mismatches=mismatches,
        )

    name_matches = _same_text(record.get("firstName"), first_name) and _same_text(record.get("lastName"), last_name)
    if not name_matches:
        mismatches.append(f"stored name is '{record.get('firstName')} {record.get('lastName')}'")
    email_matches = _same_email(record.get("emailAddress"), email)
    if not email_matches:
        mismatches.append(f"stored email is '{record.get('emailAddress')}'")

    ui = await _read_detail_view(page, record_id) if record_id else None
    if ui is not None:
        ui_name, ui_email = ui
        if not _same_text(ui_name, f"{first_name} {last_name}"):
            name_matches = False
            mismatches.append(f"page shows name '{ui_name}'")
        if not _same_email(ui_email, email):
            email_matches = False
            mismatches.append(f"page shows email '{ui_email}'")

    return ContactVerificationResult(
        exists=found_in_search,
        name_matches=name_matches,
        email_matches=email_matches,
        record_id=record_id,
        ui_checked=ui is not None,
        found_in_search=found_in_search,
        mismatches=mismatches,
    )
