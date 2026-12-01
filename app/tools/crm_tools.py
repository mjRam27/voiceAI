"""Business-level CRM tools.

This is the only surface the LLM can act through. It's framework-agnostic:
the LiveKit voice agent and the text-mode harness wrap these same methods.
Each method returns a small dict for the LLM. Where there's something to say,
the dict carries `say`, a sentence written by code, so claims about the CRM
come from verified facts rather than from the model.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Protocol

from playwright.async_api import Error as PlaywrightError, Page

from app.agent.models import ContactDraft, ContactResult, WorkflowStatus
from app.agent.state import FIELD_LABELS, ContactWorkflow, DraftValidationError
from app.browser.contacts import ContactsPage, create_contact
from app.errors import BrowserCrashedError, CRMError, WorkflowCancelled, WorkflowStateError
from app.logging_setup import log_event

log = logging.getLogger("crm.tools")


class BrowserLike(Protocol):
    async def page(self) -> Page: ...
    async def ensure_logged_in(self) -> None: ...
    async def describe(self) -> dict[str, Any]: ...


CreateFn = Callable[..., Any]  # signature of app.browser.contacts.create_contact


class CRMToolkit:
    def __init__(
        self,
        browser: BrowserLike,
        workflow: ContactWorkflow | None = None,
        *,
        review_seconds: float = 1.5,
        create_fn: CreateFn = create_contact,
    ):
        self.browser = browser
        self.workflow = workflow or ContactWorkflow()
        self.review_seconds = review_seconds
        self._create_fn = create_fn
        self._browser_lock = asyncio.Lock()  # one browser mutation at a time
        self._commit_task: asyncio.Task[ContactResult] | None = None
        self._waiters = 0
        self.on_unclaimed_result: Callable[[ContactResult, dict[str, Any]], None] | None = None

    # ------------------------------------------------------------------ tools
    def start_contact_draft(self, first_name: str | None = None, last_name: str | None = None,
                            email: str | None = None) -> dict[str, Any]:
        result = self._run_tool("start_contact_draft", lambda: self.workflow.start_new(
            first_name=first_name, last_name=last_name, email=email))
        # Open EspoCRM in the background now, while the user is still giving details, so the
        # browser is ready when they confirm. (It isn't opened at all for tour-only sessions.)
        warm = getattr(self.browser, "warm_up", None)
        if callable(warm):
            warm()
        return result

    def set_contact_details(self, first_name: str | None = None, last_name: str | None = None,
                            email: str | None = None) -> dict[str, Any]:
        def apply():
            if self.workflow.status in (WorkflowStatus.COMPLETED, WorkflowStatus.CANCELLED):
                raise WorkflowStateError("There's no open contact draft. Start a new contact instead.")
            return self.workflow.update(first_name=first_name, last_name=last_name, email=email)
        return self._run_tool("set_contact_details", apply)

    def cancel_contact_creation(self) -> dict[str, Any]:
        def apply():
            self.workflow.cancel()
            return self.workflow.state
        result = self._run_tool("cancel_contact_creation", apply)
        if result.get("ok"):
            result["say"] = "Okay, cancelled. Nothing was saved to EspoCRM."
        return result

    async def get_contact_workflow_state(self) -> dict[str, Any]:
        summary = self._summary()
        summary["browser"] = await self.browser.describe()
        return summary

    async def commit_contact_creation(self, allow_duplicate: bool = False) -> dict[str, Any]:
        """Create the contact in EspoCRM from the current draft and verify it."""
        started = time.perf_counter()
        log_event(log, tool="commit_contact_creation", workflow=self.workflow.state.workflow_id,
                  allow_duplicate=allow_duplicate)

        if not self.commit_in_progress:
            refusal = self.preflight(allow_duplicate)
            if refusal:
                return refusal
            self._commit_task = asyncio.create_task(self._run_commit(allow_duplicate))
            self._commit_task.add_done_callback(self._on_commit_done)

        # Shield: if the voice turn is interrupted, this await is cancelled but the
        # browser task keeps going to a safe end state (and reports via callback).
        self._waiters += 1
        try:
            result = await asyncio.shield(self._commit_task)
        finally:
            self._waiters -= 1
        log_event(log, tool="commit_contact_creation", outcome=result.outcome,
                  duration_ms=int((time.perf_counter() - started) * 1000))
        return self._result_for_llm(result)

    @property
    def commit_in_progress(self) -> bool:
        return self._commit_task is not None and not self._commit_task.done()

    def preflight(self, allow_duplicate: bool = False) -> dict[str, Any] | None:
        """Why a commit can't start right now, or None if it can. Deterministic:
        the LLM's opinion of whether the draft is complete doesn't matter."""
        missing = self.workflow.missing_fields()
        if missing:
            return {"ok": False, "outcome": "not_ready", "missing_fields": missing,
                    "say": f"I still need the {_join(missing)}."}
        if self.workflow.status not in (WorkflowStatus.READY, WorkflowStatus.FAILED):
            return {"ok": False, "outcome": "not_ready", "status": self.workflow.status.value,
                    "say": _status_sentence(self.workflow.status)}
        if self.workflow.state.duplicates and not allow_duplicate:
            return {"ok": False, "outcome": "duplicate_found",
                    "say": "A similar contact already exists. Should I create it anyway?"}
        return None

    # ------------------------------------------------------------- internals
    async def _run_commit(self, allow_duplicate: bool) -> ContactResult:
        wf = self.workflow
        workflow_started = time.perf_counter()
        async with self._browser_lock:
            draft = wf.begin_execution()
            wf.emit("step", step="open_contacts", status="pending")
            try:
                await self.browser.ensure_logged_in()
                page = await self.browser.page()
                result: ContactResult = await self._create_fn(
                    page,
                    draft.first_name,
                    draft.last_name,
                    str(draft.email),
                    allow_duplicate=allow_duplicate,
                    before_save=wf.lock_for_save,
                    guard=wf.check_not_cancelled,
                    on_step=self._on_step,
                    review_seconds=self.review_seconds,
                )
            except WorkflowCancelled:
                log_event(log, workflow=wf.state.workflow_id, action="commit", status="cancelled_before_save")
                await self._discard_open_form()
                return self._result("cancelled", wf.state.draft)
            except CRMError as exc:
                log.warning("commit failed: %s", exc, extra={"fields": {"workflow": wf.state.workflow_id}})
                wf.mark_failed(exc.user_message)
                return self._result("failed", wf.state.draft, error=exc.user_message)
            except PlaywrightError as exc:
                log.exception("browser error during commit")
                message = "The browser hit an error while working in EspoCRM."
                if "crash" in str(exc).lower() or "closed" in str(exc).lower():
                    message = BrowserCrashedError.user_message
                wf.mark_failed(message)
                return self._result("failed", wf.state.draft, error=message)
            except Exception:  # never leak a stack trace to the user
                log.exception("unexpected error during commit")
                wf.mark_failed("Something unexpected went wrong in the browser.")
                return self._result("failed", wf.state.draft, error="Something unexpected went wrong.")

            if result.outcome == "created_and_verified" and result.success:
                wf.mark_completed(result.record_id or "", result.record_url)
            elif result.outcome == "duplicate_found":
                wf.mark_duplicates(result.duplicates)
            else:
                wf.mark_failed(result.error or result.outcome)
            log_event(log, workflow=wf.state.workflow_id, action="workflow", outcome=result.outcome,
                      total_ms=int((time.perf_counter() - workflow_started) * 1000))
            return result

    def _on_step(self, step: str, status: str, detail: str | None = None) -> None:
        if step == "verify" and status == "active":
            self.workflow.mark_verifying()
        self.workflow.emit("step", step=step, status=status, detail=detail)

    async def _discard_open_form(self) -> None:
        try:
            await ContactsPage(await self.browser.page()).discard_form()
        except Exception:
            log.debug("discard form failed", exc_info=True)

    def _on_commit_done(self, task: asyncio.Task[ContactResult]) -> None:
        if task.cancelled() or task.exception() is not None:
            return
        result = task.result()
        payload = self._result_for_llm(result)
        self.workflow.emit("result", result=payload)
        # Nobody is awaiting the result (the voice turn was interrupted), so the
        # agent layer must announce it proactively.
        if self._waiters == 0 and self.on_unclaimed_result:
            self.on_unclaimed_result(result, payload)

    def _run_tool(self, name: str, apply: Callable[[], Any]) -> dict[str, Any]:
        log_event(log, tool=name, workflow=self.workflow.state.workflow_id)
        try:
            apply()
        except DraftValidationError as exc:
            return {"ok": False, "error": exc.message, "invalid_field": exc.field, **self._summary()}
        except WorkflowStateError as exc:
            return {"ok": False, "error": str(exc), **self._summary()}
        return {"ok": True, **self._summary()}

    def _summary(self) -> dict[str, Any]:
        state = self.workflow.state
        missing = self.workflow.missing_fields()
        summary: dict[str, Any] = {
            "status": state.status.value,
            "draft": state.draft.model_dump(mode="json"),
            "missing_fields": missing,
        }
        if state.status == WorkflowStatus.EXECUTING:
            summary["note"] = "The browser is filling the form; corrections are still applied before Save."
        if state.duplicates:
            summary["possible_duplicates"] = [d.name for d in state.duplicates]
        if state.last_error:
            summary["last_error"] = state.last_error
        if state.verified_contact_id:
            summary["verified_contact_id"] = state.verified_contact_id
        summary["next_step"] = _next_step(state.status, missing, bool(state.duplicates))
        return summary

    def _result(self, outcome: str, draft: ContactDraft, error: str | None = None) -> ContactResult:
        return ContactResult(
            outcome=outcome,  # type: ignore[arg-type]
            first_name=draft.first_name or "",
            last_name=draft.last_name or "",
            email=str(draft.email or ""),
            error=error,
        )

    def _result_for_llm(self, result: ContactResult) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": result.success, "outcome": result.outcome}
        name = f"{result.first_name} {result.last_name}".strip()
        if result.success:
            out.update(record_id=result.record_id,
                       say=f"Done. I verified that {name} was saved with {result.email}.")
        elif result.outcome == "duplicate_found":
            names = ", ".join(d.name for d in result.duplicates) or name
            out.update(possible_duplicates=[d.name for d in result.duplicates],
                       say=f"EspoCRM says a similar contact already exists ({names}). "
                           "I haven't saved anything. Create it anyway?")
        elif result.outcome == "cancelled":
            out["say"] = "Cancelled. I stopped before saving, so nothing was created."
        elif result.outcome == "validation_error":
            out.update(error=result.error, say=f"EspoCRM rejected the form: {result.error}")
        elif result.outcome == "verification_failed":
            out.update(error=result.error, record_id=result.record_id,
                       say="I clicked Save, but I couldn't verify the record in EspoCRM, "
                           "so I can't confirm it was created correctly.")
        else:
            out.update(error=result.error, say=f"{result.error or 'It failed.'} Nothing was confirmed as saved.")
        return out


def _join(fields: list[str]) -> str:
    labels = [FIELD_LABELS.get(f, f) for f in fields]
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


def _next_step(status: WorkflowStatus, missing: list[str], has_duplicates: bool) -> str:
    if status == WorkflowStatus.COLLECTING:
        return f"ask the user for the {_join(missing)}"
    if status == WorkflowStatus.READY and has_duplicates:
        return "ask whether to create it anyway despite the possible duplicate"
    if status == WorkflowStatus.READY:
        return "read the details back briefly and ask the user to confirm before creating"
    if status == WorkflowStatus.FAILED:
        return "explain the failure; offer to retry or fix the details"
    return _status_sentence(status)


def _status_sentence(status: WorkflowStatus) -> str:
    return {
        WorkflowStatus.EXECUTING: "I'm filling in the form in EspoCRM right now.",
        WorkflowStatus.SAVING: "I'm saving it now.",
        WorkflowStatus.VERIFYING: "It's saved; I'm verifying the record now.",
        WorkflowStatus.COMPLETED: "That contact is already created and verified.",
        WorkflowStatus.CANCELLED: "That contact was cancelled.",
    }.get(status, f"Status is {status.value}.")
