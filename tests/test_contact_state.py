import pytest

from app.agent.models import WorkflowStatus
from app.agent.state import ContactWorkflow, missing_required_fields
from app.errors import WorkflowStateError


def test_new_workflow_is_collecting(workflow: ContactWorkflow):
    assert workflow.status is WorkflowStatus.COLLECTING
    assert workflow.missing_fields() == ["first_name", "last_name", "email"]


def test_create_draft_with_partial_values(workflow: ContactWorkflow):
    workflow.start_new(first_name="John", last_name="Smith")
    assert workflow.state.draft.first_name == "John"
    assert workflow.state.draft.last_name == "Smith"
    assert workflow.state.draft.email is None
    assert workflow.status is WorkflowStatus.COLLECTING
    assert missing_required_fields(workflow.state.draft) == ["email"]


@pytest.mark.parametrize(
    "field,value",
    [("first_name", "Jon"), ("last_name", "Smyth"), ("email", "jon@example.com")],
)
def test_update_each_field(workflow: ContactWorkflow, field: str, value: str):
    workflow.start_new(first_name="John", last_name="Smith", email="john@example.com")
    workflow.update(**{field: value})
    assert getattr(workflow.state.draft, field) == value


def test_complete_draft_is_ready(workflow: ContactWorkflow):
    workflow.start_new(first_name="John", last_name="Smith")
    workflow.update(email="john@example.com")
    assert workflow.status is WorkflowStatus.READY


def test_correction_overwrites_and_is_recorded(workflow: ContactWorkflow):
    workflow.start_new(first_name="John", last_name="Smith", email="john@example.com")
    v0 = workflow.state.version
    workflow.update(last_name="Smyth")
    assert workflow.state.draft.last_name == "Smyth"
    assert workflow.state.version == v0 + 1
    assert [(c.field, c.old, c.new) for c in workflow.state.changes] == [("last_name", "Smith", "Smyth")]


def test_noop_update_does_not_bump_version(workflow: ContactWorkflow):
    workflow.start_new(first_name="John", last_name="Smith", email="john@example.com")
    v0 = workflow.state.version
    workflow.update(last_name="Smith")
    assert workflow.state.version == v0


def test_start_new_discards_previous_draft(workflow: ContactWorkflow):
    workflow.start_new(first_name="John", last_name="Smith", email="john@example.com")
    old_id = workflow.state.workflow_id
    workflow.start_new(first_name="Alice")
    assert workflow.state.workflow_id != old_id
    assert workflow.state.draft.email is None  # no stale data carried over


def test_cancel_changes_state(workflow: ContactWorkflow):
    workflow.start_new(first_name="John", last_name="Smith", email="john@example.com")
    workflow.cancel()
    assert workflow.status is WorkflowStatus.CANCELLED
    with pytest.raises(WorkflowStateError):
        workflow.update(last_name="Smyth")


def test_corrections_rejected_after_save_clicked(workflow: ContactWorkflow):
    workflow.start_new(first_name="John", last_name="Smith", email="john@example.com")
    draft = workflow.begin_execution()
    assert workflow.lock_for_save(draft) is None
    assert workflow.status is WorkflowStatus.SAVING
    with pytest.raises(WorkflowStateError):
        workflow.update(last_name="Smyth")
    with pytest.raises(WorkflowStateError):
        workflow.cancel()


def test_state_changes_are_published(workflow: ContactWorkflow):
    events = []
    workflow.subscribe(lambda kind, payload: events.append((kind, payload)))
    workflow.start_new(first_name="John")
    assert events and events[-1][0] == "state"
    assert events[-1][1]["state"]["draft"]["first_name"] == "John"
