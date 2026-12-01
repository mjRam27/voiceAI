import asyncio

from app.agent.session_policy import PolicyConfig, SessionPolicy


def _policy(busy=lambda: False, **cfg):
    log: list[str] = []

    async def nudge():
        log.append("nudge")

    async def warn():
        log.append("warn")

    async def end(reason):
        log.append(f"end:{reason}")

    config = PolicyConfig(**{"max_seconds": 60, "warn_before_seconds": 5, "idle_end_seconds": 0.2, **cfg})
    return SessionPolicy(config, nudge=nudge, warn=warn, end=end, busy=busy), log


async def test_silence_nudges_once_then_ends():
    p, log = _policy()
    p.user_idle()
    p.user_idle()  # a second idle signal while waiting must not nudge again
    await asyncio.sleep(0.35)
    assert log == ["nudge", "end:idle"]


async def test_answer_after_nudge_keeps_session_alive():
    p, log = _policy()
    p.user_idle()
    await asyncio.sleep(0.05)
    p.user_active()
    await asyncio.sleep(0.3)
    assert log == ["nudge"] and not p.ended


async def test_only_one_check_in_per_session():
    """After the single check-in is used, the next long silence ends the session (no second question)."""
    p, log = _policy()
    p.user_idle()
    await asyncio.sleep(0.05)
    p.user_active()          # the user answered (or background noise was heard)
    await asyncio.sleep(0.05)
    p.user_idle()            # quiet again later
    await asyncio.sleep(0.05)
    assert log == ["nudge", "end:idle"]


async def test_buttons_come_from_code_and_every_tool_returns_a_result():
    """No model-facing "buttons" tool (it caused repeats or silence); tools always return a result
    so the agent always speaks after using them."""
    from app.agent.crm_agent import CRMAgent
    from app.demo.sample_data import NEXT_STEPS
    from app.tools.crm_tools import CRMToolkit
    from tests.conftest import FakeBrowser

    agent = CRMAgent(CRMToolkit(FakeBrowser()))
    assert not hasattr(CRMAgent, "suggest_next")
    events = []
    agent.tour.subscribe(lambda kind, p: events.append(p))
    await CRMAgent.show_screen(agent, "contacts")
    assert {"action": "chips", "options": NEXT_STEPS["contacts"]} in events
    assert '"ok": true' in await CRMAgent.point_at(agent, "import-button")
    assert "error" in await CRMAgent.point_at(agent, "not-a-target")


async def test_no_idle_end_while_browser_busy():
    p, log = _policy(busy=lambda: True)
    p.user_idle()
    await asyncio.sleep(0.3)
    assert log == []


async def test_hard_time_cap_warns_then_ends():
    p, log = _policy(max_seconds=0.3, warn_before_seconds=0.1)
    p.start()
    await asyncio.sleep(0.45)
    assert log == ["warn", "end:time_limit"]
    assert p.remaining == 0


async def test_finish_is_idempotent():
    p, log = _policy()
    await p.finish("user")
    await p.finish("idle")
    assert log == ["end:user"]
