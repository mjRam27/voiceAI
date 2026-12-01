"""Builds everything one conversation needs, the same way for every mode."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from app.agent.crm_agent import CRMAgent
from app.agent.recorder import ConversationRecorder
from app.browser.frames import FrameStreamer
from app.browser.session import BrowserSession
from app.config import Settings
from app.demo.tour_tools import TourToolkit
from app.runtime import registry
from app.storage import store
from app.tools.crm_tools import CRMToolkit

Sink = Callable[[str, dict[str, Any]], None]


@dataclass
class Conversation:
    room: str
    browser: BrowserSession
    toolkit: CRMToolkit
    tour: TourToolkit
    agent: CRMAgent
    frames: FrameStreamer
    recorder: ConversationRecorder | None = None


def build_conversation(settings: Settings, room: str, sink: Sink, *, user: str | None = None,
                       kind: str = "voice") -> Conversation:
    browser = BrowserSession(settings)
    toolkit = CRMToolkit(browser, review_seconds=settings.save_review_seconds)
    recorder, extra, memory = None, [], ""
    if user:
        db = store()
        extra = db.list_contacts(user)
        memory = db.memory_for_agent(user)
        recorder = ConversationRecorder(db, room, user, kind)
        toolkit.workflow.subscribe(recorder.on_event)
    tour = TourToolkit(extra)
    reg = registry()
    frames = FrameStreamer(browser, put=lambda jpeg: reg.put_frame(room, jpeg),
                           notify=lambda seq: sink("frame", {"seq": seq}))
    toolkit.workflow.subscribe(sink)
    toolkit.workflow.subscribe(frames.on_workflow_event)
    tour.subscribe(sink)
    return Conversation(room=room, browser=browser, toolkit=toolkit, tour=tour,
                        agent=CRMAgent(toolkit, tour, memory), frames=frames, recorder=recorder)
