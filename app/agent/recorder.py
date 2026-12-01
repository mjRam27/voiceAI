"""Records a conversation for the user's history, the agent's memory and billing."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.storage import Store

log = logging.getLogger("crm.history")

HEARTBEAT_S = 10


class ConversationRecorder:
    def __init__(self, store: Store, conv_id: str, user: str, kind: str):
        self.store, self.conv_id, self.user, self.kind = store, conv_id, user, kind
        self.outcomes: list[str] = []
        self._beat: asyncio.Task | None = None
        self._done = False

    def start(self) -> None:
        self.store.start_conversation(self.conv_id, self.user, self.kind)
        self._beat = asyncio.create_task(self._heartbeat())

    async def _heartbeat(self) -> None:
        while not self._done:
            await asyncio.sleep(HEARTBEAT_S)
            self._safe(self.store.touch, self.conv_id)

    def message(self, role: str, text: str) -> None:
        self._safe(self.store.add_message, self.conv_id, role, text)

    def on_event(self, kind: str, payload: dict[str, Any]) -> None:
        """Workflow listener: remember verified outcomes (never unverified claims)."""
        if kind != "result":
            return
        r = payload.get("result", {})
        if r.get("ok"):
            self.outcomes.append(r.get("say", "created a contact").replace("Done. ", ""))
        elif r.get("outcome") in ("cancelled", "duplicate_found", "failed", "verification_failed"):
            self.outcomes.append(f"contact creation {r['outcome'].replace('_', ' ')}")

    def finish(self, reason: str) -> None:
        if self._done:
            return
        self._done = True
        if self._beat and not self._beat.done():
            self._beat.cancel()
        self._safe(self.store.end_conversation, self.conv_id, reason, "; ".join(self.outcomes))

    def _safe(self, fn, *args) -> None:
        try:
            fn(*args)
        except Exception:  # history must never break a live conversation
            log.exception("history write failed")
