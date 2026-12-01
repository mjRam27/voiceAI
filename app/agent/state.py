"""The contact workflow state machine.

All state lives here, outside the LLM. The LLM can only *request* changes
through the tools; this class decides whether a change is allowed and what
the resulting state is.

Every mutation is synchronous (no `await`), so on a single asyncio event loop
each one is atomic with respect to the browser task. That is what makes the
"last correction before Save" check race-free (see `lock_for_save`).
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Callable

from pydantic import ValidationError

from app.agent.models import (
    EDITABLE_STATUSES,
    REQUIRED_FIELDS,
    ContactDraft,
    ContactWorkflowState,
    DuplicateMatch,
    FieldChange,
    WorkflowStatus,
)
from app.errors import WorkflowCancelled, WorkflowStateError
from app.logging_setup import log_event, mask_email

log = logging.getLogger("crm.workflow")

Listener = Callable[[str, dict[str, Any]], None]

FIELD_LABELS = {"first_name": "first name", "last_name": "last name", "email": "email address"}


class DraftValidationError(ValueError):
    """User-supplied value failed validation. `message` is speakable."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


def missing_required_fields(draft: ContactDraft) -> list[str]:
    return [name for name in REQUIRED_FIELDS if getattr(draft, name) in (None, "")]


def validate_draft_values(**values: str | None) -> dict[str, str]:
    """Validate and normalise a partial set of field values."""
    cleaned = {k: v for k, v in values.items() if v is not None}
    try:
        parsed = ContactDraft(**cleaned)
    except ValidationError as exc:
        error = exc.errors()[0]
        field = str(error["loc"][0])
        label = FIELD_LABELS.get(field, field)
        if field == "email":
            raise DraftValidationError(field, f"'{cleaned.get('email')}' isn't a valid email address.") from None
        raise DraftValidationError(field, f"That {label} isn't valid: {error['msg'].lower()}.") from None
    return {k: getattr(parsed, k) for k in cleaned}


class ContactWorkflow:
    def __init__(self) -> None:
        self.state = ContactWorkflowState(workflow_id=_new_id())
        self._listeners: list[Listener] = []

    # ----- observers (the voice layer forwards these to the UI) -------------
    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def emit(self, kind: str, **data: Any) -> None:
        payload = {"workflow_id": self.state.workflow_id, "ts": time.time(), **data}
        for listener in list(self._listeners):
            try:
                listener(kind, payload)
            except Exception:  # a broken UI listener must never break the workflow
                log.exception("listener failed")

    def _publish_state(self) -> None:
        self.emit("state", state=self.snapshot())

    # ----- queries ----------------------------------------------------------
    @property
    def status(self) -> WorkflowStatus:
        return self.state.status

    def missing_fields(self) -> list[str]:
        return missing_required_fields(self.state.draft)

    def snapshot(self) -> dict[str, Any]:
        data = self.state.model_dump(mode="json")
        data["missing_fields"] = self.missing_fields()
        return data

    # ----- draft lifecycle --------------------------------------------------
    def start_new(self, **values: str | None) -> ContactWorkflowState:
        """Discard any unsaved draft and start a fresh one."""
        if self.status in (WorkflowStatus.EXECUTING, WorkflowStatus.SAVING, WorkflowStatus.VERIFYING):
            raise WorkflowStateError("I'm still working on the current contact. Cancel it first if you want to start over.")
        cleaned = validate_draft_values(**values)
        self.state = ContactWorkflowState(workflow_id=_new_id(), draft=ContactDraft(**cleaned))
        log_event(log, workflow=self.state.workflow_id, action="start_draft", fields=",".join(cleaned) or "none")
        self._recompute_status(force_publish=True)
        return self.state

    def update(self, **values: str | None) -> ContactWorkflowState:
        """Apply user corrections. A correction always overrides the old value."""
        if self.status in (WorkflowStatus.SAVING, WorkflowStatus.VERIFYING):
            raise WorkflowStateError("Too late to change it: I've already clicked Save and I'm verifying the record.")
        if self.status == WorkflowStatus.COMPLETED:
            raise WorkflowStateError("That contact is already saved. Editing saved contacts isn't supported in this prototype.")
        if self.status == WorkflowStatus.CANCELLED:
            raise WorkflowStateError("That contact was cancelled. Start a new one instead.")

        cleaned = validate_draft_values(**values)
        changes = []
        for field, new in cleaned.items():
            old = getattr(self.state.draft, field)
            if old != new:
                changes.append(FieldChange(field=field, old=old, new=new))
                log_event(
                    log,
                    workflow=self.state.workflow_id,
                    field=field,
                    old=_safe(field, old),
                    new=_safe(field, new),
                    status=self.status.value,
                )
        if not changes:
            return self.state

        self.state = self.state.model_copy(
            update={
                "draft": self.state.draft.model_copy(update=cleaned),
                "version": self.state.version + 1,
                "changes": [*self.state.changes, *changes],
                "duplicates": [],  # new values -> the old duplicate warning no longer applies
            }
        )
        if self.status == WorkflowStatus.EXECUTING:
            self._publish_state()
        else:
            self._recompute_status(force_publish=True)
        return self.state

    def cancel(self) -> ContactWorkflowState:
        if self.status in (WorkflowStatus.SAVING, WorkflowStatus.VERIFYING):
            raise WorkflowStateError("Too late to cancel: Save was already clicked. I'm verifying the record now.")
        if self.status == WorkflowStatus.COMPLETED:
            raise WorkflowStateError("That contact is already saved, so there's nothing to cancel.")
        self._set_status(WorkflowStatus.CANCELLED)
        return self.state

    # ----- transitions driven by the commit task ----------------------------
    def begin_execution(self) -> ContactDraft:
        if self.status == WorkflowStatus.FAILED:
            self._recompute_status()
        if self.status != WorkflowStatus.READY:
            raise WorkflowStateError(f"Can't create the contact while status is {self.status.value}.")
        self.state = self.state.model_copy(update={"last_error": None})
        self._set_status(WorkflowStatus.EXECUTING)
        return self.state.draft

    def check_not_cancelled(self) -> None:
        if self.status == WorkflowStatus.CANCELLED:
            raise WorkflowCancelled()

    def lock_for_save(self, filled: ContactDraft) -> ContactDraft | None:
        """Called immediately before the browser clicks Save.

        Returns None and moves to SAVING if the form matches the latest draft.
        Returns the newer draft if a correction arrived while the form was being
        filled (the caller re-fills and calls again). Raises WorkflowCancelled if
        the user cancelled. Being synchronous, nothing can interleave between this
        check and the status change.
        """
        self.check_not_cancelled()
        if self.state.draft != filled:
            return self.state.draft
        self._set_status(WorkflowStatus.SAVING)
        return None

    def mark_verifying(self) -> None:
        self._set_status(WorkflowStatus.VERIFYING)

    def mark_completed(self, record_id: str, record_url: str | None) -> None:
        self.state = self.state.model_copy(update={"verified_contact_id": record_id, "record_url": record_url})
        self._set_status(WorkflowStatus.COMPLETED)

    def mark_failed(self, error: str) -> None:
        self.state = self.state.model_copy(update={"last_error": error})
        self._set_status(WorkflowStatus.FAILED)

    def mark_duplicates(self, duplicates: list[DuplicateMatch]) -> None:
        """EspoCRM flagged possible duplicates; nothing was saved. Back to READY."""
        self.state = self.state.model_copy(update={"duplicates": duplicates})
        self._set_status(WorkflowStatus.READY)

    # ----- internals --------------------------------------------------------
    def _recompute_status(self, force_publish: bool = False) -> None:
        self._set_status(WorkflowStatus.COLLECTING if self.missing_fields() else WorkflowStatus.READY,
                         force_publish=force_publish)

    def _set_status(self, status: WorkflowStatus, force_publish: bool = True) -> None:
        """Change status and publish one state event (skipped if nothing changed and not forced)."""
        old = self.state.status
        self.state = self.state.model_copy(update={"status": status})
        if old != status:
            log_event(log, workflow=self.state.workflow_id, transition=f"{old.value}->{status.value}")
        if old != status or force_publish:
            self._publish_state()


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def _safe(field: str, value: str | None) -> str | None:
    return mask_email(value) if field == "email" else value
