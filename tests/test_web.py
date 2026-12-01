"""Web layer: auth, CSRF, limits, and a full fallback conversation over HTTP + SSE."""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from pydantic import SecretStr

from app.config import get_settings
from app.runtime import SessionRegistry, LimitError, reset_registry
from app.web.auth import Auth, Signer
from app.web.server import create_app
from tests.scripted_llm import ScriptedLLM

ORIGIN = {"Origin": "http://127.0.0.1"}  # TestServer host; overwritten per client below


def _settings(**overrides):
    base = get_settings().model_copy(update={
        "public_base_url": "", "google_client_id": "", "google_client_secret": SecretStr(""),
        "resend_api_key": SecretStr(""), "resend_from": "", "openai_api_key": SecretStr("test-key"),
        "llm_provider": "openai", "livekit_url": "", "livekit_api_key": "",
        "livekit_api_secret": SecretStr(""), "allowed_emails": (), "auth_dev_bypass": "auto",
    })
    return base.model_copy(update=overrides)


@pytest.fixture(autouse=True)
def _fresh_registry():
    reset_registry()
    yield
    reset_registry()


async def _client(settings) -> TestClient:
    app = create_app(settings, llm_factory=ScriptedLLM, warm_browser=False)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def _origin(client: TestClient) -> dict[str, str]:
    return {"Origin": f"http://{client.server.host}:{client.server.port}"}


# ------------------------------------------------------------------ signing

def test_signer_round_trip_and_tamper_detection():
    s = Signer("secret")
    token = s.dumps({"email": "a@b.co"}, 60)
    assert s.loads(token)["email"] == "a@b.co"
    assert s.loads(token[:-2] + "xx") is None
    assert Signer("other").loads(token) is None
    assert s.loads(s.dumps({"email": "a@b.co"}, -1)) is None  # expired


def test_registry_limits():
    reg = SessionRegistry(max_concurrent=2, per_user_per_day=2, max_seconds=60)
    reg.reserve("a", "voice")
    reg.reserve("b", "voice")
    with pytest.raises(LimitError):
        reg.reserve("c", "voice")  # concurrency cap
    reg.reserve("a", "voice")  # replaces a's own session
    with pytest.raises(LimitError):
        reg.reserve("a", "voice")  # daily cap


# ------------------------------------------------------------- auth & csrf

async def test_post_without_same_origin_is_blocked():
    client = await _client(_settings())
    try:
        r = await client.post("/api/fallback/start")
        assert r.status == 403
        r = await client.post("/api/fallback/start", headers={"Origin": "https://evil.example"})
        assert r.status == 403
    finally:
        await client.close()


async def test_paid_endpoints_require_sign_in_when_deployed():
    settings = _settings(public_base_url="https://voice.example", resend_api_key=SecretStr("re_x"),
                         resend_from="Agent <a@voice.example>")
    client = await _client(settings)
    try:
        headers = {"Origin": "https://voice.example"}
        assert (await client.post("/api/token", headers=headers)).status == 401
        assert (await client.post("/api/fallback/start", headers=headers)).status == 401
        assert (await client.get("/api/crm")).status == 401
        r = await client.get("/app", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "/login"
    finally:
        await client.close()


async def test_email_code_sign_in(monkeypatch):
    sent: dict[str, str] = {}

    async def fake_send(self, email, code):
        sent[email] = code
        return True

    monkeypatch.setattr(Auth, "_send_code", fake_send)
    # http base URL: over https the cookie is Secure and a plain-http test client won't send it back.
    settings = _settings(public_base_url="http://voice.example", resend_api_key=SecretStr("re_x"),
                         resend_from="Agent <a@voice.example>")
    client = await _client(settings)
    h = {"Origin": "http://voice.example"}
    try:
        assert (await client.post("/auth/email/start", json={"email": "not-an-email"}, headers=h)).status == 400
        assert (await client.post("/auth/email/start", json={"email": "Ann@Example.com"}, headers=h)).status == 200
        code = sent["ann@example.com"]
        bad = await client.post("/auth/email/verify", json={"email": "ann@example.com", "code": "000000"
                                                            if code != "000000" else "111111"}, headers=h)
        assert bad.status == 400
        ok = await client.post("/auth/email/verify", json={"email": "ann@example.com", "code": code}, headers=h)
        assert ok.status == 200
        me = await (await client.get("/api/me")).json()
        assert me["user"]["email"] == "ann@example.com"
        # Code is single-use.
        again = await client.post("/auth/email/verify", json={"email": "ann@example.com", "code": code}, headers=h)
        assert again.status == 400
    finally:
        await client.close()


async def test_security_headers_present():
    client = await _client(_settings())
    try:
        r = await client.get("/api/config")
        assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        body = await r.json()
        assert "openai_api_key" not in json.dumps(body) and "test-key" not in json.dumps(body)
    finally:
        await client.close()


async def test_voice_token_reports_fallback_when_livekit_missing():
    client = await _client(_settings())
    try:
        r = await client.post("/api/token", headers=_origin(client))
        assert r.status == 503 and (await r.json())["fallback"] is True
    finally:
        await client.close()


# ------------------------------------------------------------ fallback mode

async def _read_events(resp, until_kind: str, timeout: float = 10.0) -> list[dict]:
    events: list[dict] = []

    async def read():
        async for raw in resp.content:
            line = raw.decode().strip()
            if line.startswith("data: "):
                event = json.loads(line[6:])
                events.append(event)
                if event["kind"] == until_kind:
                    return

    await asyncio.wait_for(read(), timeout)
    return events


async def test_fallback_conversation_greets_tours_and_ends():
    client = await _client(_settings())
    h = _origin(client)
    try:
        start = await client.post("/api/fallback/start", headers=h)
        assert start.status == 200, await start.text()
        started = await start.json()
        cid = started["cid"]
        assert (await client.get(f"/api/fallback/events/{cid}")).status == 404  # no stream key -> refused
        stream = await client.get(f"/api/fallback/events/{cid}?k={started['stream']}")

        greeting = await _read_events(stream, "say")
        assert greeting[-1]["text"].startswith("Hi")

        r = await client.post("/api/fallback/turn", json={"cid": cid, "text": "Show me the deals"}, headers=h)
        assert r.status == 200
        events = await _read_events(stream, "say")
        assert {"kind": "ui", "action": "navigate", "screen": "deals"} in events
        assert events[-1]["text"] == "This is the deals screen."

        await client.post("/api/fallback/end", json={"cid": cid}, headers=h)
        end = await _read_events(stream, "end")
        assert end[-1]["reason"] == "user"
        # The conversation is gone; further turns are refused.
        r = await client.post("/api/fallback/turn", json={"cid": cid, "text": "hello"}, headers=h)
        assert r.status == 404
    finally:
        await client.close()


async def test_fallback_rejects_oversized_and_foreign_conversations():
    client = await _client(_settings())
    h = _origin(client)
    try:
        r = await client.post("/api/fallback/turn", json={"cid": "crm-nope", "text": "hi"}, headers=h)
        assert r.status == 404
        r = await client.post("/api/fallback/turn", data="x" * 70_000, headers={**h, "Content-Type": "application/json"})
        assert r.status in (404, 413)
    finally:
        await client.close()
