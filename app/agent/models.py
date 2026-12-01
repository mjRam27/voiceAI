"""Typed domain models. These are the contract between the LLM tools,
the workflow state machine, and the browser automation."""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

# Letters (any script), digits, spaces and . ' - _ ; EspoCRM caps names at 100 chars.
PersonName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[\w .'\-]+$"),
]

REQUIRED_FIELDS: tuple[str, ...] = ("first_name", "last_name", "email")


class ContactDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    first_name: PersonName | None = None
    last_name: PersonName | None = None
    email: EmailStr | None = None

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.first_name, self.last_name) if p)


class WorkflowStatus(str, Enum):
    COLLECTING = "collecting"   # some required fields still missing
    READY = "ready"             # complete draft, nothing sent to the browser yet
    EXECUTING = "executing"     # browser is filling the form; corrections still accepted
    SAVING = "saving"           # Save clicked: point of no return, draft locked
    VERIFYING = "verifying"     # checking the stored record independently
    COMPLETED = "completed"     # verified in EspoCRM
    CANCELLED = "cancelled"
    FAILED = "failed"


# Statuses in which the draft may still change.
EDITABLE_STATUSES = {
    WorkflowStatus.COLLECTING,
    WorkflowStatus.READY,
    WorkflowStatus.EXECUTING,
    WorkflowStatus.FAILED,
}
TERMINAL_STATUSES = {WorkflowStatus.COMPLETED, WorkflowStatus.CANCELLED}


class FieldChange(BaseModel):
    field: str
    old: str | None
    new: str | None


class DuplicateMatch(BaseModel):
    record_id: str | None = None
    name: str


class ContactWorkflowState(BaseModel):
    workflow_id: str
    draft: ContactDraft = Field(default_factory=ContactDraft)
    status: WorkflowStatus = WorkflowStatus.COLLECTING
    version: int = 0
    changes: list[FieldChange] = Field(default_factory=list)
    duplicates: list[DuplicateMatch] = Field(default_factory=list)
    last_error: str | None = None
    verified_contact_id: str | None = None
    record_url: str | None = None


class ContactVerificationResult(BaseModel):
    exists: bool
    name_matches: bool
    email_matches: bool
    record_id: str | None = None
    ui_checked: bool = False
    found_in_search: bool = False
    mismatches: list[str] = Field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.exists and self.name_matches and self.email_matches


ContactOutcome = Literal[
    "created_and_verified",
    "duplicate_found",
    "cancelled",
    "validation_error",
    "verification_failed",
    "failed",
    "not_ready",
]


class ContactResult(BaseModel):
    outcome: ContactOutcome
    first_name: str
    last_name: str
    email: str
    record_id: str | None = None
    record_url: str | None = None
    error: str | None = None
    duplicates: list[DuplicateMatch] = Field(default_factory=list)
    verification: ContactVerificationResult | None = None

    @property
    def success(self) -> bool:
        # Success is *derived* from verification; it cannot be set directly.
        return (
            self.outcome == "created_and_verified"
            and self.verification is not None
            and self.verification.verified
        )
