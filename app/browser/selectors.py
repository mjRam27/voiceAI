"""Every EspoCRM selector lives here. Derived from inspecting the live demo
(see scripts/inspect_espocrm.py and section 5 of docs/ARCHITECTURE.md).

Why `data-name` attributes rather than labels or visible text:
EspoCRM renders its forms from entity metadata, and each field's `data-name`
is the metadata field name (`firstName`, `emailAddress`, ...). Those names are
part of EspoCRM's API contract, so they're stable across UI themes, layouts
and languages, whereas labels are translated and the inputs carry no
<label for=...> association. No positional (nth-child) selectors are used.
"""

from __future__ import annotations

import re

# --- login (the public demo pre-fills "admin" / hidden password "1") ---------
LOGIN_FORM = "#login-form"
LOGIN_USERNAME = "#field-userName"
LOGIN_PASSWORD = "#field-password"
LOGIN_BUTTON = "#btn-login"

# --- navigation -------------------------------------------------------------
# Note: the #navbar container itself has zero height in EspoCRM's layout, so
# Playwright treats it as hidden. A visible nav link is the "logged in" signal.
APP_SHELL = "#navbar a.nav-link:visible"
NAV_CONTACTS = '#navbar a.nav-link[href="#Contact"]'
CONTACTS_HASH = "#Contact"

# --- list view header -------------------------------------------------------
CREATE_CONTACT_BUTTON = '.page-header a[data-name="create"][href="#Contact/create"]'

# --- create / edit form -----------------------------------------------------
FIELD_FIRST_NAME = '.record input[data-name="firstName"]'
FIELD_LAST_NAME = '.record input[data-name="lastName"]'
FIELD_EMAIL = '.record .field[data-name="emailAddress"] input.email-address'
SAVE_BUTTON = '.record button[data-action="save"]'
CANCEL_BUTTON = '.record button[data-action="cancel"]'

FORM_FIELDS: dict[str, str] = {
    "first_name": FIELD_FIRST_NAME,
    "last_name": FIELD_LAST_NAME,
    "email": FIELD_EMAIL,
}

# Client-side validation errors render as Bootstrap popovers next to the cell.
VALIDATION_POPOVER = ".popover.in .popover-content"
INVALID_CELL = ".record .cell.has-error"

# --- dialogs ----------------------------------------------------------------
OPEN_MODAL = ".modal.in"
# "The record you are creating might already exist" -> [Create] [Cancel]
DUPLICATE_MODAL = '.modal.in:has(.modal-footer button[data-name="save"]):has-text("already exist")'
DUPLICATE_MODAL_CREATE = f'{DUPLICATE_MODAL} .modal-footer button[data-name="save"]'
DUPLICATE_MODAL_CANCEL = f'{DUPLICATE_MODAL} .modal-footer button[data-name="cancel"]'
DUPLICATE_MODAL_ROWS = f"{DUPLICATE_MODAL} .modal-body tbody tr"
# Generic confirm dialog (e.g. "discard unsaved changes?")
CONFIRM_MODAL_BUTTON = '.modal.in .modal-footer button[data-name="confirm"]'

# --- detail view after save -------------------------------------------------
DETAIL_NAME = '.record .field[data-name="name"]'
DETAIL_EMAIL = '.record .field[data-name="emailAddress"]'
CONTACT_VIEW_URL = re.compile(r"#Contact/view/([A-Za-z0-9]+)")

# Toast EspoCRM shows for errors, e.g. <div id="notification" class="alert alert-danger">Not valid</div>
NOTIFICATION = "#notification.alert"
