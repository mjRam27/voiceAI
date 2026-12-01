import pytest

from app.agent.models import ContactDraft
from app.agent.state import ContactWorkflow, DraftValidationError, missing_required_fields


def test_missing_email():
    assert missing_required_fields(ContactDraft(first_name="John", last_name="Smith")) == ["email"]


def test_complete_draft_has_nothing_missing():
    draft = ContactDraft(first_name="John", last_name="Smith", email="john@example.com")
    assert missing_required_fields(draft) == []


@pytest.mark.parametrize("bad", ["john", "john@", "john at example dot com", "@example.com", "a b@example.com"])
def test_invalid_email_rejected(workflow: ContactWorkflow, bad: str):
    workflow.start_new(first_name="John", last_name="Smith")
    with pytest.raises(DraftValidationError) as info:
        workflow.update(email=bad)
    assert info.value.field == "email"
    assert workflow.state.draft.email is None  # invalid value never enters state


def test_invalid_name_rejected(workflow: ContactWorkflow):
    with pytest.raises(DraftValidationError):
        workflow.start_new(first_name="<script>")


def test_whitespace_is_stripped(workflow: ContactWorkflow):
    workflow.start_new(first_name="  John ", last_name=" Smith", email=" john@example.com ")
    assert workflow.state.draft.first_name == "John"
    assert workflow.state.draft.email == "john@example.com"


def test_unicode_and_punctuated_names_are_allowed(workflow: ContactWorkflow):
    workflow.start_new(first_name="Zoë", last_name="O'Brien-Núñez", email="zoe@example.com")
    assert workflow.state.draft.last_name == "O'Brien-Núñez"


def test_overlong_name_rejected(workflow: ContactWorkflow):
    with pytest.raises(DraftValidationError):
        workflow.start_new(first_name="x" * 101)


def test_tool_reports_invalid_email_without_raising(toolkit):
    toolkit.start_contact_draft(first_name="John", last_name="Smith")
    result = toolkit.set_contact_details(email="not-an-email")
    assert result["ok"] is False
    assert result["invalid_field"] == "email"
    assert result["missing_fields"] == ["email"]
