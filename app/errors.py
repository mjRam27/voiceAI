"""Error categories. Each carries a short, speakable `user_message`;
the technical detail stays in the exception text and the logs."""

from __future__ import annotations


class CRMError(Exception):
    user_message = "Something went wrong in the CRM."

    def __init__(self, detail: str = "", user_message: str | None = None):
        super().__init__(detail or self.user_message)
        if user_message:
            self.user_message = user_message


class CRMUnavailableError(CRMError):
    user_message = "I couldn't reach EspoCRM. The demo site may be down."


class BrowserNavigationError(CRMError):
    user_message = "The CRM page didn't load the way I expected."


class BrowserCrashedError(CRMError):
    user_message = "The browser crashed. I've restarted it, so we can try again."


class CRMValidationError(CRMError):
    user_message = "EspoCRM rejected the form."


class CRMSaveError(CRMError):
    user_message = "EspoCRM didn't confirm the save."


class CRMVerificationError(CRMError):
    user_message = "I saved the form, but couldn't verify the record in EspoCRM."


class WorkflowCancelled(Exception):
    """Raised inside the commit task when the user cancels before Save."""


class WorkflowStateError(Exception):
    """An operation that isn't allowed in the current workflow status."""
