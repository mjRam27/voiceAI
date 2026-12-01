"""Validating and normalising imported contacts (CSV import and quick-add).

The browser parses and maps the CSV for the preview, but the server re-validates
every row: nothing from the client is trusted.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$")
NAME_RE = re.compile(r"^[\w .'\-]{1,60}$")
STATUSES = {"new": "New", "lead": "Lead", "customer": "Customer"}
MAX_ROWS = 2000
FIELD_MAX = {"company": 80, "phone": 30, "title": 60, "city": 40, "source": 30}


def _clean(value: Any, limit: int = 80) -> str:
    return " ".join(str(value or "").split())[:limit]


def normalise(row: dict[str, Any], owner: str) -> tuple[dict[str, Any] | None, str | None]:
    """One row -> (contact, None) or (None, reason it was skipped)."""
    first, last = _clean(row.get("first_name"), 60), _clean(row.get("last_name"), 60)
    full = _clean(row.get("name"), 120)
    if full and not (first and last):  # "Ada Lovelace" -> first/last
        parts = full.split(" ")
        first, last = first or parts[0], last or " ".join(parts[1:])
    if not first or not last:
        return None, "missing first or last name"
    if not (NAME_RE.match(first) and NAME_RE.match(last)):
        return None, "name has unsupported characters"
    email = _clean(row.get("email"), 120).lower()
    if not EMAIL_RE.match(email):
        return None, "missing or invalid email"
    status = STATUSES.get(_clean(row.get("status"), 20).lower(), "New")
    contact = {
        "id": "u" + secrets.token_hex(6), "name": f"{first} {last}", "first_name": first, "last_name": last,
        "email": email, "status": status, "owner": owner, "last_contact_days": 0, "last_contact": "Imported now",
        "company_id": None, "imported": True,
        **{k: (_clean(row.get(k), n) or ("Import" if k == "source" else "—")) for k, n in FIELD_MAX.items()},
    }
    return contact, None


def prepare(rows: list[dict[str, Any]], existing_emails: set[str], owner: str) -> dict[str, Any]:
    """Validate, de-duplicate (within the file and against existing contacts) and sort by name."""
    added, skipped, seen = [], [], set(existing_emails)
    for i, row in enumerate(rows[:MAX_ROWS], start=1):
        contact, reason = normalise(row if isinstance(row, dict) else {}, owner)
        if contact is None:
            skipped.append({"row": i, "reason": reason})
        elif contact["email"] in seen:
            skipped.append({"row": i, "reason": "duplicate email"})
        else:
            seen.add(contact["email"])
            added.append(contact)
    if len(rows) > MAX_ROWS:
        skipped.append({"row": MAX_ROWS + 1, "reason": f"only the first {MAX_ROWS} rows are imported"})
    added.sort(key=lambda c: (c["last_name"].lower(), c["first_name"].lower()))
    return {"contacts": added, "skipped": skipped}
