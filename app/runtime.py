"""In-process shared state between the web server and agent jobs.

The web server and the LiveKit job run in the same process (thread executor),
so a lock-protected registry is enough. This is what enforces the concurrency
cap and per-user daily limit, and where live browser frames are kept.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field


class LimitError(Exception):
    def __init__(self, message: str, retry_after: int = 60):
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after


@dataclass
class ConversationRecord:
    room: str
    user: str
    kind: str  # "voice" | "fallback"
    created: float = field(default_factory=time.time)
    expires: float = 0.0
    ended: bool = False
    allowed_s: int = 0  # this conversation's length: min(session cap, the user's remaining free minutes)


class SessionRegistry:
    def __init__(self, *, max_concurrent: int, per_user_per_day: int, max_seconds: int):
        self.max_concurrent = max_concurrent
        self.per_user_per_day = per_user_per_day
        self.max_seconds = max_seconds
        self._lock = threading.Lock()
        self._rooms: dict[str, ConversationRecord] = {}
        self._daily: dict[str, deque[float]] = defaultdict(deque)
        self._frames: dict[str, tuple[int, bytes]] = {}

    def _active(self) -> list[ConversationRecord]:
        now = time.time()
        for r in self._rooms.values():
            if not r.ended and r.expires < now:
                r.ended = True
        return [r for r in self._rooms.values() if not r.ended]

    def reserve(self, user: str, kind: str, allowed_s: int | None = None) -> ConversationRecord:
        with self._lock:
            now = time.time()
            day = self._daily[user]
            while day and day[0] < now - 86_400:
                day.popleft()
            if len(day) >= self.per_user_per_day:
                raise LimitError("You've reached today's conversation limit. Please come back tomorrow.", 3600)
            # One live conversation per user: a new one replaces the old, *before* the
            # cap check, so reloading the page never locks a user out by their own session.
            others = [r for r in self._active() if r.user != user]
            if len(others) >= self.max_concurrent:
                raise LimitError("All demo slots are busy right now. Please try again in a minute.", 60)
            for r in self._active():
                if r.user == user:
                    r.ended = True
            day.append(now)
            allowed = min(self.max_seconds, allowed_s if allowed_s is not None else self.max_seconds)
            record = ConversationRecord(room=f"crm-{secrets.token_hex(5)}", user=user, kind=kind,
                                        expires=now + allowed + 60, allowed_s=allowed)
            self._rooms[record.room] = record
            return record

    def get(self, room: str) -> ConversationRecord | None:
        with self._lock:
            return self._rooms.get(room)

    def end(self, room: str) -> None:
        with self._lock:
            if room in self._rooms:
                self._rooms[room].ended = True
            self._frames.pop(room, None)

    def is_active(self, room: str) -> bool:
        with self._lock:
            return any(r.room == room for r in self._active())

    # ---------------------------------------------------- live browser frames
    def put_frame(self, room: str, jpeg: bytes) -> int:
        with self._lock:
            seq = self._frames.get(room, (0, b""))[0] + 1
            self._frames[room] = (seq, jpeg)
            return seq

    def get_frame(self, room: str) -> tuple[int, bytes] | None:
        with self._lock:
            return self._frames.get(room)


class RateLimiter:
    """Sliding-window limiter: at most `limit` hits per `window` seconds per key."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def hit(self, key: str, limit: int, window: float) -> bool:
        with self._lock:
            now = time.time()
            q = self._hits[key]
            while q and q[0] < now - window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True


_registry: SessionRegistry | None = None
_registry_lock = threading.Lock()
limiter = RateLimiter()


def reset_registry() -> None:
    """Tests only: start from an empty registry."""
    global _registry
    with _registry_lock:
        _registry = None


def registry() -> SessionRegistry:
    global _registry
    with _registry_lock:
        if _registry is None:
            from app.config import get_settings

            s = get_settings()
            _registry = SessionRegistry(max_concurrent=s.max_concurrent_sessions,
                                        per_user_per_day=s.sessions_per_user_per_day,
                                        max_seconds=s.max_session_seconds)
        return _registry
