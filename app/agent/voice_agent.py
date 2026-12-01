"""LiveKit voice agent: model setup, the UI bridge and the job entrypoint."""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
from typing import Any

import certifi
import httpx2 as httpx  # the HTTP client the OpenAI SDK and plugin use
import openai as openai_sdk
from livekit import rtc
from livekit.agents import AgentServer, AgentSession, JobContext, JobExecutorType, JobProcess, JobRequest
from livekit.agents.metrics import EOUMetrics, LLMMetrics, TTSMetrics
# LiveKit plugins must be registered on the main thread, so they're imported here
# at module load (main.py imports this module before starting the web thread).
from livekit.plugins import anthropic, openai, silero

from app.agent.conversation import build_conversation
from app.agent.crm_agent import CRMAgent  # noqa: F401  (re-exported for text mode and tests)
from app.agent.prompts import GOODBYE_TEXT, GREETING_CHIPS, GREETING_TEXT, NUDGE_INSTRUCTIONS, WARN_INSTRUCTIONS
from app.agent.session_policy import PolicyConfig, SessionPolicy
from app.config import Settings, get_settings
from app.logging_setup import configure_logging, log_event
from app.runtime import registry

log = logging.getLogger("crm.agent")

UI_TOPIC = "crm.workflow"


# --------------------------------------------------------------------------- models

# Building a TLS context parses the whole CA bundle (~0.5 s on Windows). Each OpenAI plugin
# made its own, three per session, which blocked the agent for ~1.5 s right when it should
# greet. One context is built at startup and shared by one client per session.
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())


def openai_client(settings: Settings) -> openai_sdk.AsyncClient:
    """One OpenAI client per session, shared by speech-to-text, the LLM and text-to-speech."""
    return openai_sdk.AsyncClient(
        api_key=settings.openai_api_key.get_secret_value(),
        max_retries=0,
        http_client=httpx.AsyncClient(
            verify=_SSL_CONTEXT,
            timeout=httpx.Timeout(connect=15.0, read=30.0, write=10.0, pool=5.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=50, keepalive_expiry=120),
        ),
    )


def build_llm(settings: Settings, client: openai_sdk.AsyncClient | None = None):
    if settings.llm_provider == "anthropic":
        return anthropic.LLM(
            model=settings.resolved_llm_model, api_key=settings.anthropic_api_key.get_secret_value()
        )
    if client is not None:
        return openai.LLM(model=settings.resolved_llm_model, client=client)
    return openai.LLM(model=settings.resolved_llm_model, api_key=settings.openai_api_key.get_secret_value())


# Steers transcription toward the words this demo actually hears.
STT_KEYWORDS = ["EspoCRM", "CRM", "contact", "contacts", "email", "Smyth", "Smith", "Lumen Analytics",
                "forecast", "pipeline", "deals", "dashboard", "cancel", "example.com"]
STT_PROMPT = ("A user talking to a voice assistant about a CRM: contacts, names, email addresses, deals, "
              "forecast. Write the words in the language spoken, in Latin script.")
# Models that accept a list of languages and keyword hints (see livekit.plugins.openai.stt).
_CONTEXT_STT_MODELS = ("gpt-transcribe", "gpt-live-transcribe")


def build_stt(settings: Settings, client: openai_sdk.AsyncClient | None = None) -> openai.STT:
    """Pin transcription to the expected languages. A bare 'en' hint isn't enough:
    with gpt-4o-transcribe, accented English was sometimes written in Telugu or Urdu script."""
    auth: dict[str, Any] = {"client": client} if client else {"api_key": settings.openai_api_key.get_secret_value()}
    if settings.stt_model.startswith(_CONTEXT_STT_MODELS):
        return openai.STT(model=settings.stt_model, language=list(settings.stt_languages),
                          keywords=STT_KEYWORDS, prompt=STT_PROMPT, **auth)
    # Older models take a single language and no keywords.
    return openai.STT(model=settings.stt_model, language=settings.stt_languages[0], prompt=STT_PROMPT, **auth)


def build_voice_session(settings: Settings, vad: Any, client: openai_sdk.AsyncClient | None = None) -> AgentSession:
    client = client or openai_client(settings)
    return AgentSession(
        stt=build_stt(settings, client),
        llm=build_llm(settings, client),
        tts=openai.TTS(model=settings.tts_model, voice=settings.tts_voice, client=client),
        vad=vad,
        turn_handling={
            # Stop talking as soon as the user really speaks over the agent.
            "interruption": {"enabled": True, "min_duration": 0.4},
            "endpointing": {"min_delay": 0.4, "max_delay": 2.5},
        },
        user_away_timeout=settings.idle_nudge_seconds,
        max_tool_steps=6,
    )


# ------------------------------------------------------------------- UI bridge

class UiBridge:
    """Forwards workflow events, tour commands, agent state and latency metrics
    to the web UI over the LiveKit data channel. Purely observational."""

    def __init__(self, room: rtc.Room) -> None:
        self.room = room
        self._tasks: set[asyncio.Task] = set()

    def send(self, kind: str, payload: dict[str, Any]) -> None:
        if self.room.connection_state != rtc.ConnectionState.CONN_CONNECTED:
            return
        data = json.dumps({"kind": kind, **payload}, default=str)
        task = asyncio.create_task(self.room.local_participant.publish_data(data, reliable=True, topic=UI_TOPIC))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def on_metrics(self, metrics: Any) -> None:
        if isinstance(metrics, EOUMetrics):
            self._metric("end_of_utterance", metrics.end_of_utterance_delay)
            self._metric("transcription", metrics.transcription_delay)
        elif isinstance(metrics, LLMMetrics):
            self._metric("llm_first_token", metrics.ttft)
        elif isinstance(metrics, TTSMetrics):
            self._metric("tts_first_audio", metrics.ttfb)

    def _metric(self, name: str, seconds: float) -> None:
        if seconds is None or seconds < 0:
            return
        ms = int(seconds * 1000)
        log_event(log, metric=name, ms=ms)
        self.send("metric", {"name": name, "ms": ms})


# ----------------------------------------------------------------- entrypoint

# Thread executor: jobs share the process with the web server, so the session
# registry (limits, live browser frames) is shared without extra infrastructure.
server = AgentServer(job_executor_type=JobExecutorType.THREAD)


def _load_vad():
    # 0.4 s of silence ends an utterance (default 0.55 s): ~0.15 s faster replies, while normal
    # pauses mid-sentence still don't cut the user off.
    return silero.VAD.load(min_silence_duration=0.4)


def _prewarm(proc: JobProcess) -> None:
    proc.userdata["vad"] = _load_vad()


server.setup_fnc = _prewarm


async def _on_request(req: JobRequest) -> None:
    """Accept only rooms this server created. Declining with terminate=False tells LiveKit
    "not available here", so it offers the job to the next agent. That lets the local laptop
    and the deployed server share one LiveKit project without stealing each other's calls."""
    if registry().is_active(req.room.name):
        await req.accept()
    else:
        log_event(log, action="decline_room", room=req.room.name, reason="not created by this server")
        await req.reject(terminate=False)


@server.rtc_session(on_request=_on_request)
async def entrypoint(ctx: JobContext) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    reg = registry()
    room_name = ctx.room.name

    # Only rooms minted by our token endpoint (signed-in users, within limits) get an agent.
    record = reg.get(room_name)
    if record is None or not reg.is_active(room_name):
        # e.g. a browser tab reconnecting to a room from before a restart
        log_event(log, logging.WARNING, action="reject_room", room=room_name)
        ctx.shutdown(reason="unknown room")
        return

    await ctx.connect()
    bridge = UiBridge(ctx.room)
    convo = build_conversation(settings, room_name, bridge.send, user=record.user, kind="voice")
    recorder = convo.recorder
    client = openai_client(settings)
    session = build_voice_session(settings, ctx.proc.userdata.get("vad") or _load_vad(), client)

    session.on("metrics_collected", lambda ev: bridge.on_metrics(ev.metrics))

    def on_tools(ev: Any) -> None:
        for call in ev.function_calls:
            bridge.send("tool", {"name": call.name, "args": call.arguments})

    session.on("function_tools_executed", on_tools)

    def announce(result: Any, payload: dict[str, Any]) -> None:
        # The tool call that started the commit was cancelled by an interruption;
        # report the (verified or failed) outcome now, from code-written facts.
        session.generate_reply(instructions=f"Tell the user, in one short sentence: {payload['say']}")

    convo.toolkit.on_unclaimed_result = announce

    # ---- cost controls: 6-minute cap, one idle nudge, then end after silence
    async def nudge() -> None:
        session.generate_reply(instructions=NUDGE_INSTRUCTIONS)
        bridge.send("ui", {"action": "chips", "options": convo.tour.current_suggestions() or GREETING_CHIPS})

    async def warn() -> None:
        bridge.send("session", {"warning": "30s"})
        session.generate_reply(instructions=WARN_INSTRUCTIONS)

    async def end(reason: str) -> None:
        if reason == "time_limit" and allowed_s < settings.max_session_seconds:
            reason = "free_minutes"  # the session was cut short by the user's remaining free time
        bridge.send("end", {"reason": reason, "message": GOODBYE_TEXT.get(reason, GOODBYE_TEXT["user"])})
        try:
            handle = session.say(GOODBYE_TEXT.get(reason, GOODBYE_TEXT["user"]), allow_interruptions=False)
            await asyncio.wait_for(handle.wait_for_playout(), timeout=8)
        except Exception:
            log.debug("goodbye speech failed", exc_info=True)
        if recorder:
            recorder.finish(reason)
        reg.end(room_name)
        try:
            await ctx.delete_room()
        except Exception:
            log.debug("delete_room failed", exc_info=True)
        ctx.shutdown(reason=reason)

    allowed_s = record.allowed_s or settings.max_session_seconds  # free minutes left, capped at 6 min
    policy = SessionPolicy(
        PolicyConfig(max_seconds=allowed_s, idle_end_seconds=settings.idle_end_seconds,
                     warn_before_seconds=min(30, allowed_s / 3)),
        nudge=nudge, warn=warn, end=end, busy=lambda: convo.toolkit.commit_in_progress, name=room_name,
    )

    def on_user_state(ev: Any) -> None:
        if ev.new_state == "speaking":
            policy.user_active()
        elif ev.new_state == "away":
            policy.user_idle()

    def on_item(ev: Any) -> None:
        role = getattr(ev.item, "role", None)
        if role == "user":  # typed messages count as activity too
            policy.user_active()
        if recorder and role in ("user", "assistant"):
            recorder.message(role, getattr(ev.item, "text_content", "") or "")

    session.on("user_state_changed", on_user_state)
    session.on("conversation_item_added", on_item)

    async def shutdown() -> None:
        if recorder:
            recorder.finish("disconnected")
        reg.end(room_name)
        await convo.browser.close()
        await client.close()

    ctx.add_shutdown_callback(shutdown)

    await session.start(agent=convo.agent, room=ctx.room)
    if recorder:
        recorder.start()
    policy.start()
    bridge.send("session", {"deadline": policy.deadline, "limit_s": allowed_s,
                            "idle_end_s": settings.idle_end_seconds})
    bridge.send("state", {"workflow_id": convo.toolkit.workflow.state.workflow_id,
                          "state": convo.toolkit.workflow.snapshot()})

    # The agent opens the conversation with a fixed greeting: say() goes straight to
    # text-to-speech, with no LLM round trip, so it starts talking as soon as you connect.
    # (The EspoCRM browser isn't opened here; it starts once the user begins a contact.)
    session.say(GREETING_TEXT)
    bridge.send("ui", {"action": "chips", "options": GREETING_CHIPS})
