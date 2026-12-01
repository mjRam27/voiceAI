"""Text conversations over HTTP + Server-Sent Events.

Two users of the same machinery:

* FallbackManager (/api/fallback/*): the live demo when realtime voice
  (LiveKit) is unavailable. The browser does speech-to-text and text-to-speech;
  the server runs the same CRMAgent and tools. Auth: the session cookie.
* WidgetManager (/api/widget/*): the browser shortcut that walks users
  through any website. Runs the read-only PageGuideAgent. Auth: a personal
  shortcut token (Bearer), because cookies aren't sent from other sites.

Both enforce free minutes, the concurrency cap, the idle and time policy, and
record history.

    POST {prefix}/start              -> {cid, stream, limit_s, ...}
    GET  {prefix}/events/{cid}?k=... -> text/event-stream
    POST {prefix}/turn   {cid, text[, page]}
    POST {prefix}/idle   {cid}
    POST {prefix}/end    {cid}
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from typing import Any, Callable

from aiohttp import web
from livekit.agents import Agent, AgentSession
from livekit.agents.llm import ChatMessage

from app.agent.conversation import build_conversation
from app.agent.page_guide import GREETING as PAGE_GREETING
from app.agent.page_guide import PageContext, PageGuideAgent
from app.agent.prompts import (GOODBYE_TEXT, GREETING_CHIPS, GREETING_INSTRUCTIONS, NUDGE_INSTRUCTIONS,
                               WARN_INSTRUCTIONS)
from app.agent.recorder import ConversationRecorder
from app.agent.session_policy import PolicyConfig, SessionPolicy
from app.config import Settings
from app.logging_setup import log_event
from app.runtime import LimitError, limiter, registry
from app.storage import store
from app.web.auth import Auth, User, _json

log = logging.getLogger("crm.fallback")

MAX_TEXT = 500
MAX_TURNS = 60
REAP_AFTER = 90  # seconds without any request -> conversation is closed
MIN_START_SECONDS = 20


class TextConversation:
    def __init__(self, cid: str, user: User, session: AgentSession):
        self.cid = cid
        self.user = user
        self.session = session
        self.stream_key = secrets.token_urlsafe(18)
        self.subscribers: set[asyncio.Queue] = set()
        self.backlog: list[dict[str, Any]] = []
        self.turn_lock = asyncio.Lock()
        self.turns = 0
        self.last_seen = time.time()
        self.policy: SessionPolicy | None = None
        self.recorder: ConversationRecorder | None = None
        self.allowed_s = 0
        self.closed = False
        self.cleanup: Callable[[], Any] | None = None
        self.busy: Callable[[], bool] = lambda: False
        self.page: PageContext | None = None

    def publish(self, kind: str, payload: dict[str, Any]) -> None:
        event = {"kind": kind, **payload}
        self.backlog = (self.backlog + [event])[-50:]
        for q in list(self.subscribers):
            q.put_nowait(event)


class TextConversationManager:
    prefix = "/api/fallback"
    kind = "fallback"
    greeting = GREETING_INSTRUCTIONS

    def __init__(self, settings: Settings, auth: Auth, llm_factory: Callable[[], Any] | None = None,
                 warm_browser: bool = True):
        self.settings = settings
        self.auth = auth
        self._llm_factory = llm_factory
        self.warm_browser = warm_browser
        self.conversations: dict[str, TextConversation] = {}
        self._reaper: asyncio.Task | None = None

    # ------------------------------------------------------------ to override
    def user_for(self, request: web.Request) -> User | None:
        return self.auth.current_user(request)

    def build_agent(self, conv: TextConversation) -> Agent:
        raise NotImplementedError

    def routes(self) -> list[web.RouteDef]:
        p = self.prefix
        return [web.post(f"{p}/start", self.start), web.get(f"{p}/events/{{cid}}", self.events),
                web.post(f"{p}/turn", self.turn), web.post(f"{p}/idle", self.idle), web.post(f"{p}/end", self.end)]

    def _llm(self):
        if self._llm_factory:
            return self._llm_factory()
        from app.agent.voice_agent import build_llm

        return build_llm(self.settings)

    def _owned(self, request: web.Request, cid: str) -> TextConversation:
        user = self.user_for(request)
        conv = self.conversations.get(cid)
        if not user or not conv or conv.user.key != user.key or conv.closed:
            raise web.HTTPNotFound(text=json.dumps({"error": "Conversation not found or ended."}),
                                   content_type="application/json")
        conv.last_seen = time.time()
        return conv

    # ---------------------------------------------------------------- start
    async def start(self, request: web.Request) -> web.Response:
        user = self.user_for(request)
        if not user:
            raise web.HTTPUnauthorized(text='{"error":"Please sign in."}', content_type="application/json")
        if not limiter.hit(f"start:{self.kind}:{user.key}", 10, 600):
            return web.json_response({"error": "Too many new conversations. Wait a few minutes."}, status=429)
        start_body = await _json(request, limit=48_000)
        if self.settings.missing_llm_settings():
            return web.json_response({"error": "The AI model isn't configured on the server."}, status=503)
        quota = store().quota(user.key)
        if quota["remaining_s"] < MIN_START_SECONDS:
            return web.json_response({"error": "You've used your free minutes.", "upgrade": True, "quota": quota},
                                     status=402)
        try:
            record = registry().reserve(user.key, self.kind, allowed_s=quota["remaining_s"])
        except LimitError as exc:
            return web.json_response({"error": exc.message}, status=429, headers={"Retry-After": str(exc.retry_after)})

        for old in [c for c in self.conversations.values() if c.user.key == user.key]:
            await self._close(old, "replaced", speak=False)

        session = AgentSession(llm=self._llm(), vad=None, turn_handling={"turn_detection": None})
        conv = TextConversation(record.room, user, session)
        conv.allowed_s = record.allowed_s
        self.conversations[conv.cid] = conv
        agent = self.build_agent(conv)
        if conv.page is not None:
            conv.page.update(start_body.get("page"))

        def on_item(ev: Any) -> None:
            item = ev.item
            if isinstance(item, ChatMessage) and item.text_content:
                if item.role == "assistant":
                    conv.publish("say", {"text": item.text_content})
                if conv.recorder and item.role in ("user", "assistant"):
                    conv.recorder.message(item.role, _strip_page(item.text_content))

        session.on("conversation_item_added", on_item)

        async def nudge() -> None:
            session.generate_reply(instructions=NUDGE_INSTRUCTIONS)
            chips = self.suggestions(conv)
            if chips:
                conv.publish("ui", {"action": "chips", "options": chips})

        async def warn() -> None:
            conv.publish("session", {"warning": "30s"})
            session.generate_reply(instructions=WARN_INSTRUCTIONS)

        async def end(reason: str) -> None:
            if reason == "time_limit" and conv.allowed_s < self.settings.max_session_seconds:
                reason = "free_minutes"
            await self._close(conv, reason, speak=True)

        conv.policy = SessionPolicy(
            PolicyConfig(max_seconds=conv.allowed_s, idle_end_seconds=self.settings.idle_end_seconds,
                         warn_before_seconds=min(30, conv.allowed_s / 3)),
            nudge=nudge, warn=warn, end=end, busy=conv.busy, name=conv.cid)

        await session.start(agent)
        if conv.recorder:
            conv.recorder.start()
        conv.policy.start()
        await self.after_start(conv)
        session.generate_reply(instructions=self.greeting)
        self._ensure_reaper()
        log_event(log, action=f"{self.kind}_start", cid=conv.cid)
        return web.json_response({"cid": conv.cid, "stream": conv.stream_key, "deadline": conv.policy.deadline,
                                  "limit_s": conv.allowed_s, "idle_nudge_s": self.settings.idle_nudge_seconds,
                                  "idle_end_s": self.settings.idle_end_seconds, "quota": quota})

    async def after_start(self, conv: TextConversation) -> None:
        pass

    def suggestions(self, conv: TextConversation) -> list[str]:
        """Suggestion buttons shown with the idle check-in (added by code, not the model)."""
        return []

    # --------------------------------------------------------------- events
    async def events(self, request: web.Request) -> web.StreamResponse:
        conv = self.conversations.get(request.match_info["cid"])
        key = request.query.get("k", "")
        if not conv or conv.closed or not secrets.compare_digest(key, conv.stream_key):
            raise web.HTTPNotFound()
        conv.last_seen = time.time()
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                           "X-Accel-Buffering": "no", **self.extra_headers()})
        await resp.prepare(request)
        queue: asyncio.Queue = asyncio.Queue()
        conv.subscribers.add(queue)
        try:
            for event in conv.backlog:  # replay what happened before the stream connected
                await resp.write(_sse(event))
            while not conv.closed or not queue.empty():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    await resp.write(b": keep-alive\n\n")
                    continue
                await resp.write(_sse(event))
                if event["kind"] == "end":
                    break
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            conv.subscribers.discard(queue)
        return resp

    def extra_headers(self) -> dict[str, str]:
        return {}

    # ----------------------------------------------------------------- turns
    async def turn(self, request: web.Request) -> web.Response:
        body = await _json(request, limit=48_000)
        conv = self._owned(request, str(body.get("cid", "")))
        text = " ".join(str(body.get("text", "")).split())[:MAX_TEXT]
        if not text:
            return web.json_response({"error": "Empty message."}, status=400)
        if not limiter.hit(f"turn:{conv.cid}", 12, 30):
            return web.json_response({"error": "Slow down a little."}, status=429)
        if conv.turns >= MAX_TURNS:
            return web.json_response({"error": "This conversation has reached its limit."}, status=429)
        if conv.turn_lock.locked():
            return web.json_response({"error": "Still answering the last message."}, status=409)
        async with conv.turn_lock:
            conv.turns += 1
            conv.policy and conv.policy.user_active()
            if conv.page is not None:
                conv.page.update(body.get("page"))
            try:
                await asyncio.wait_for(conv.session.run(user_input=self.user_input(conv, text)), timeout=60)
            except asyncio.TimeoutError:
                conv.publish("say", {"text": "Sorry, that took too long. Could you say it again?"})
            except Exception:
                log.exception("text turn failed")
                conv.publish("say", {"text": "Sorry, something went wrong on my side. Please try again."})
        return web.json_response({"ok": True})

    def user_input(self, conv: TextConversation, text: str) -> str:
        return text

    async def idle(self, request: web.Request) -> web.Response:
        body = await _json(request)
        conv = self._owned(request, str(body.get("cid", "")))
        if conv.policy:
            conv.policy.user_idle()
        return web.json_response({"ok": True})

    async def end(self, request: web.Request) -> web.Response:
        body = await _json(request)
        conv = self._owned(request, str(body.get("cid", "")))
        if conv.policy:
            await conv.policy.finish("user")
        else:
            await self._close(conv, "user", speak=False)
        return web.json_response({"ok": True})

    # -------------------------------------------------------------- closing
    async def _close(self, conv: TextConversation, reason: str, speak: bool) -> None:
        if conv.closed:
            return
        message = GOODBYE_TEXT.get(reason, GOODBYE_TEXT["user"])
        if speak:
            conv.publish("say", {"text": message})
        conv.publish("end", {"reason": reason, "message": message})
        conv.closed = True
        if conv.policy and not conv.policy.ended:
            conv.policy.ended = True
        if conv.recorder:
            conv.recorder.finish(reason)
        registry().end(conv.cid)
        self.conversations.pop(conv.cid, None)
        try:
            await conv.session.aclose()
        except Exception:
            log.debug("session close failed", exc_info=True)
        if conv.cleanup:
            try:
                await conv.cleanup()
            except Exception:
                log.debug("cleanup failed", exc_info=True)
        log_event(log, action=f"{self.kind}_end", cid=conv.cid, reason=reason, turns=conv.turns)

    def _ensure_reaper(self) -> None:
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.create_task(self._reap())

    async def _reap(self) -> None:
        while self.conversations:
            await asyncio.sleep(10)
            now = time.time()
            for conv in list(self.conversations.values()):
                if now - conv.last_seen > REAP_AFTER and not conv.subscribers:
                    await self._close(conv, "idle", speak=False)

    async def close_all(self) -> None:
        for conv in list(self.conversations.values()):
            await self._close(conv, "user", speak=False)


class FallbackManager(TextConversationManager):
    """The live demo without LiveKit: the same CRM agent, tools and EspoCRM browser."""

    def build_agent(self, conv: TextConversation) -> Agent:
        convo = build_conversation(self.settings, conv.cid, conv.publish, user=conv.user.key, kind="fallback")
        conv.recorder = convo.recorder
        conv.busy = lambda: convo.toolkit.commit_in_progress
        conv.cleanup = convo.browser.close
        convo.toolkit.on_unclaimed_result = lambda r, p: conv.session.generate_reply(
            instructions=f"Tell the user, in one short sentence: {p['say']}")
        conv._convo = convo  # type: ignore[attr-defined]
        return convo.agent

    # The EspoCRM browser starts lazily when the user begins a contact (CRMToolkit.start_contact_draft).

    async def after_start(self, conv: TextConversation) -> None:
        conv.publish("ui", {"action": "chips", "options": GREETING_CHIPS})

    def suggestions(self, conv: TextConversation) -> list[str]:
        return conv._convo.tour.current_suggestions() or GREETING_CHIPS  # type: ignore[attr-defined]


class WidgetManager(TextConversationManager):
    """The browser shortcut: a read-only walkthrough agent for any website."""

    prefix = "/api/widget"
    kind = "shortcut"
    greeting = PAGE_GREETING

    def user_for(self, request: web.Request) -> User | None:
        header = request.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        email = store().widget_user(token) if token else None
        return User(email=email, name=email.split("@")[0], provider="shortcut") if email else None

    def build_agent(self, conv: TextConversation) -> Agent:
        conv.page = PageContext()
        db = store()
        conv.recorder = ConversationRecorder(db, conv.cid, conv.user.key, self.kind)
        return PageGuideAgent(conv.page, conv.publish, memory=db.memory_for_agent(conv.user.key))

    def user_input(self, conv: TextConversation, text: str) -> str:
        page = conv.page
        where = f"[on page: {page.title[:80]} | {page.url[:120]}]" if page and page.url else ""
        return f"{where}\n{text}" if where else text

    def extra_headers(self) -> dict[str, str]:
        return {"Access-Control-Allow-Origin": "*"}


def _strip_page(text: str) -> str:
    """Don't store page-location prefixes in the user's history."""
    return text.split("\n", 1)[1] if text.startswith("[on page:") and "\n" in text else text


def _sse(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event, default=str)}\n\n".encode()
