"""Conversation limits that save money: a hard time cap and an idle policy.

- Hard cap (default 6 min, or less if the user's free minutes run out): warn
  once shortly before, then end the session.
- Idle: after `idle_nudge_seconds` of silence (default 40 s) the agent checks in
  with ONE question, at most once per session. If there's no answer within
  `idle_end_seconds` (default 20 s), the session ends. Once the check-in has
  been used, the next long silence ends the session directly.
- Background noise can't re-arm the check-in: speaking only cancels a pending end.
- Never check in or end for idleness while the browser is busy (a commit runs).

Framework-agnostic: the voice, fallback and shortcut modes all drive it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from app.logging_setup import log_event

log = logging.getLogger("crm.policy")

Action = Callable[[], Awaitable[None]]


@dataclass
class PolicyConfig:
    max_seconds: float = 360.0
    warn_before_seconds: float = 30.0
    idle_end_seconds: float = 20.0
    max_nudges: int = 1


class SessionPolicy:
    def __init__(
        self,
        config: PolicyConfig,
        *,
        nudge: Action,
        warn: Action,
        end: Callable[[str], Awaitable[None]],
        busy: Callable[[], bool] = lambda: False,
        name: str = "",
    ) -> None:
        self.config = config
        self._nudge, self._warn, self._end, self._busy = nudge, warn, end, busy
        self.name = name
        self.started_at = time.time()
        self.deadline = self.started_at + config.max_seconds
        self.nudges = 0
        self.ended = False
        self._cap_task: asyncio.Task | None = None
        self._idle_task: asyncio.Task | None = None

    @property
    def nudged(self) -> bool:
        return self.nudges >= self.config.max_nudges

    def start(self) -> None:
        self._cap_task = asyncio.create_task(self._run_cap())

    @property
    def remaining(self) -> float:
        return max(0.0, self.deadline - time.time())

    async def _run_cap(self) -> None:
        warn_at = self.config.max_seconds - self.config.warn_before_seconds
        if warn_at > 0:
            await asyncio.sleep(warn_at)
            if not self.ended:
                await self._safe(self._warn)
            await asyncio.sleep(self.config.warn_before_seconds)
        else:
            await asyncio.sleep(self.config.max_seconds)
        await self.finish("time_limit")

    # ----------------------------------------------------------- idle events
    def user_active(self) -> None:
        """The user spoke or typed: cancel a pending idle end. (It doesn't re-arm the check-in.)"""
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()

    def user_idle(self) -> None:
        """The user has been quiet for the idle threshold."""
        if self.ended or self._busy():
            return
        if self._idle_task and not self._idle_task.done():
            return
        self._idle_task = asyncio.create_task(self._idle_cycle())

    async def _idle_cycle(self) -> None:
        if self.nudges < self.config.max_nudges:
            self.nudges += 1
            log_event(log, session=self.name, action="idle_nudge", nudge=self.nudges)
            await self._safe(self._nudge)
            await asyncio.sleep(self.config.idle_end_seconds)
        if self._busy():
            return
        await self.finish("idle")

    # --------------------------------------------------------------- ending
    async def finish(self, reason: str) -> None:
        if self.ended:
            return
        self.ended = True
        log_event(log, session=self.name, action="session_end", reason=reason,
                  duration_s=int(time.time() - self.started_at))
        for task in (self._idle_task, self._cap_task):
            if task and not task.done() and task is not asyncio.current_task():
                task.cancel()
        await self._end(reason)

    async def _safe(self, action: Action) -> None:
        try:
            await action()
        except Exception:
            log.exception("policy action failed")
