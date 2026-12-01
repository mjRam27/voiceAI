"""Tools for the guided tour of the sample CRM.

Same principle as the EspoCRM tools: the LLM chooses *what* to show; this code
validates the request against the dataset, emits a UI command (navigate, point,
open, suggest) and returns the facts the agent is allowed to state.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from app.demo import sample_data as data
from app.logging_setup import log_event

log = logging.getLogger("crm.tour")

Listener = Callable[[str, dict[str, Any]], None]
MAX_CHIPS = 3
MAX_CHIP_LEN = 40


class TourToolkit:
    def __init__(self, extra_contacts: list[dict[str, Any]] | None = None) -> None:
        self.screen = "home"
        self.extra = extra_contacts or []  # the signed-in user's imported contacts
        self._listeners: list[Listener] = []

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def _ui(self, action: str, **payload: Any) -> None:
        log_event(log, tool="tour", action=action, **{k: v for k, v in payload.items() if isinstance(v, str)})
        for listener in list(self._listeners):
            try:
                listener("ui", {"action": action, **payload})
            except Exception:
                log.exception("ui listener failed")

    # ------------------------------------------------------------------ tools
    def show_screen(self, screen: str) -> dict[str, Any]:
        screen = screen.strip().lower()
        if screen not in data.SCREENS:
            return {"ok": False, "error": f"Unknown screen '{screen}'.", "screens": data.SCREENS}
        self.screen = screen
        self._ui("navigate", screen=screen)
        self.suggest_next(data.NEXT_STEPS.get(screen, []))  # buttons come from code, not the model
        return {"ok": True, "screen": screen, "facts": data.screen_summary(screen, self.extra),
                "can_point_at": data.TOUR_TARGETS[screen]}

    def point_at(self, target: str) -> dict[str, Any]:
        target = target.strip()
        allowed = set(data.TOUR_TARGETS[self.screen]) | {f"nav-{s}" for s in data.SCREENS}
        if target not in allowed:
            return {"ok": False, "error": f"'{target}' isn't on the {self.screen} screen.",
                    "can_point_at": sorted(allowed)}
        self._ui("point", target=target)
        return {"ok": True, "target": target}

    def search_contacts(self, query: str) -> dict[str, Any]:
        query = query.strip()[:60]
        if not query:
            return {"ok": False, "error": "Empty search."}
        self.screen = "contacts"
        result = data.search_contacts(query, extra=self.extra)
        self._ui("navigate", screen="contacts")
        self._ui("search", query=query)
        return {"ok": True, **result}

    def open_record(self, kind: str, name: str) -> dict[str, Any]:
        kind = kind.strip().lower()
        if kind not in ("contact", "company", "deal"):
            return {"ok": False, "error": "kind must be contact, company or deal."}
        record = data.find_record(kind, name, self.extra)
        if record is None:
            return {"ok": False, "error": f"No {kind} matching '{name}' in the sample CRM."}
        screen = {"contact": "contacts", "company": "companies", "deal": "deals"}[kind]
        if self.screen != screen:
            self.screen = screen
            self._ui("navigate", screen=screen)
        self._ui("open", kind=kind, id=record["id"])
        return {"ok": True, "kind": kind, "record": record}

    def open_message(self, which: str) -> dict[str, Any]:
        """Open a sample-inbox message by number ("1") or sender/subject text, staying on the Inbox."""
        inbox = data.dataset()["inbox"]
        q = which.strip().lower()
        index = None
        if q.isdigit() and 1 <= int(q) <= len(inbox):
            index = int(q) - 1
        else:
            for i, m in enumerate(inbox):
                if q and (q in m["from"].lower() or q in m["subject"].lower() or q in m["company"].lower()):
                    index = i
                    break
        if index is None:
            return {"ok": False, "error": f"No inbox message matching '{which}'.",
                    "messages": [f"{i + 1}. {m['from']}: {m['subject']}" for i, m in enumerate(inbox)]}
        if self.screen != "inbox":
            self.screen = "inbox"
            self._ui("navigate", screen="inbox")
        self.open_message_index = index
        self._ui("open_message", index=index)
        m = inbox[index]
        return {"ok": True, "number": index + 1, "from": m["from"], "company": m["company"], "subject": m["subject"],
                "body": m.get("body") or m["preview"], "suggested_replies": m.get("suggested", [])}

    def draft_reply(self, text: str) -> dict[str, Any]:
        """Put a reply into the open sample message's reply box. The user reviews it and presses Send."""
        text = " ".join(text.split())[:600]
        if not text:
            return {"ok": False, "error": "Empty reply."}
        index = getattr(self, "open_message_index", None)
        if index is None:
            return {"ok": False, "error": "Open a message first with open_message."}
        self._ui("draft_reply", index=index, text=text)
        return {"ok": True, "note": "The reply is in the reply box of the sample inbox. The user presses Send "
                                    "(it's demo data, nothing is emailed)."}

    def suggest_next(self, options: list[str]) -> dict[str, Any]:
        clean = [o.strip()[:MAX_CHIP_LEN] for o in options if o and o.strip()][:MAX_CHIPS]
        self._ui("chips", options=clean)
        return {"ok": True, "shown": clean}

    def current_suggestions(self) -> list[str]:
        return data.NEXT_STEPS.get(self.screen, [])

    def overview(self) -> dict[str, Any]:
        return {"ok": True, "company": data.COMPANY_NAME, "screen": self.screen, **data.overview(self.extra)}
