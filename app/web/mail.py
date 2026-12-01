"""Connect a Gmail account: read the inbox and send mail, from the Inbox screen only.

* OAuth 2.0 with PKCE and offline access, scopes gmail.readonly + gmail.send.
* Tokens are stored encrypted (AES-GCM, key derived from SESSION_SECRET).
* Message bodies are returned as plain text; the UI never renders mail HTML.
* Sending: at most 5 recipients, size caps, and 20 sends per user per day.
* The voice agent has no mail tools: reading and sending are the user's own actions.

Google treats gmail.readonly as a "restricted" scope. Until the app passes
Google's verification, only test users added in the Cloud console can connect.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import logging
import re
import secrets
import time
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from app.config import Settings
from app.logging_setup import log_event, mask_email
from app.runtime import limiter
from app.storage import store
from app.web.auth import GOOGLE_AUTH, GOOGLE_TOKEN, GOOGLE_USERINFO, Auth, _json

log = logging.getLogger("crm.mail")

SCOPES = "openid email https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
REVOKE = "https://oauth2.googleapis.com/revoke"
EMAIL_RE = re.compile(r"^[^@\s,<>]{1,64}@[^@\s,<>]+\.[A-Za-z]{2,}$")
MAX_SENDS_PER_DAY = 20
TIMEOUT = aiohttp.ClientTimeout(total=15)


class MailError(Exception):
    pass


class Mail:
    def __init__(self, settings: Settings, auth: Auth):
        self.settings = settings
        self.auth = auth

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get("/auth/gmail/connect", self.connect), web.get("/auth/gmail/callback", self.callback),
            web.get("/api/mail/status", self.status), web.get("/api/mail/messages", self.messages),
            web.get("/api/mail/messages/{id}", self.message), web.post("/api/mail/send", self.send),
            web.post("/api/mail/disconnect", self.disconnect),
        ]

    @property
    def available(self) -> bool:
        return self.settings.google_enabled and bool(self.settings.session_secret.get_secret_value())

    def _user(self, request: web.Request):
        user = self.auth.current_user(request)
        if not user:
            raise web.HTTPUnauthorized(text='{"error":"Please sign in."}', content_type="application/json")
        return user

    def _redirect_uri(self, request: web.Request) -> str:
        base = self.settings.public_base_url or f"{request.scheme}://{request.host}"
        return base + "/auth/gmail/callback"

    # ------------------------------------------------------------- connect
    async def connect(self, request: web.Request) -> web.Response:
        user = self._user(request)
        if not self.available:
            raise web.HTTPFound("/app?mail=unavailable")
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        params = {"client_id": self.settings.google_client_id, "redirect_uri": self._redirect_uri(request),
                  "response_type": "code", "scope": SCOPES, "state": state, "access_type": "offline",
                  "prompt": "consent", "include_granted_scopes": "true", "login_hint": user.email,
                  "code_challenge": challenge, "code_challenge_method": "S256"}
        resp = web.HTTPFound(f"{GOOGLE_AUTH}?{urlencode(params)}")
        resp.set_cookie("mva_gmail", self.auth.signer.dumps({"s": state, "v": verifier, "u": user.key}, 600),
                        max_age=600, httponly=True, samesite="Lax", secure=self.settings.secure_cookies, path="/auth")
        return resp

    async def callback(self, request: web.Request) -> web.Response:
        user = self._user(request)
        pending = self.auth.signer.loads(request.cookies.get("mva_gmail", ""))
        code, state = request.query.get("code"), request.query.get("state")
        if not pending or pending.get("u") != user.key or not code or not secrets.compare_digest(state or "", pending["s"]):
            raise web.HTTPFound("/app?mail=failed")
        async with aiohttp.ClientSession(timeout=TIMEOUT) as http:
            r = await http.post(GOOGLE_TOKEN, data={
                "code": code, "client_id": self.settings.google_client_id,
                "client_secret": self.settings.google_client_secret.get_secret_value(),
                "redirect_uri": self._redirect_uri(request), "grant_type": "authorization_code",
                "code_verifier": pending["v"]})
            if r.status != 200:
                log_event(log, logging.WARNING, action="gmail_token", status=r.status)
                raise web.HTTPFound("/app?mail=failed")
            tok = await r.json()
            granted = set(tok.get("scope", "").split())
            if not {"https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.send"} <= granted:
                raise web.HTTPFound("/app?mail=scopes")
            info = await (await http.get(GOOGLE_USERINFO, headers={"Authorization": f"Bearer {tok['access_token']}"})).json()
        store().save_mail(user.key, "gmail", info.get("email", user.email), {
            "access_token": tok["access_token"], "refresh_token": tok.get("refresh_token"),
            "expires_at": time.time() + int(tok.get("expires_in", 3600))})
        log_event(log, action="gmail_connected", user=mask_email(user.email))
        resp = web.HTTPFound("/app?mail=connected")
        resp.del_cookie("mva_gmail", path="/auth")
        return resp

    async def disconnect(self, request: web.Request) -> web.Response:
        user = self._user(request)
        acct = store().get_mail(user.key)
        if acct:
            token = acct["token"].get("refresh_token") or acct["token"].get("access_token")
            try:
                async with aiohttp.ClientSession(timeout=TIMEOUT) as http:
                    await http.post(REVOKE, data={"token": token})
            except aiohttp.ClientError:
                pass
        store().delete_mail(user.key)
        return web.json_response({"ok": True})

    async def status(self, request: web.Request) -> web.Response:
        user = self._user(request)
        acct = store().get_mail(user.key)
        return web.json_response({"available": self.available, "connected": bool(acct),
                                  "address": acct["address"] if acct else None,
                                  "sends_left_today": MAX_SENDS_PER_DAY - store().mail_sends_today(user.key)})

    # --------------------------------------------------------------- tokens
    async def _token(self, user_key: str) -> str:
        acct = store().get_mail(user_key)
        if not acct:
            raise MailError("not_connected")
        tok = acct["token"]
        if tok.get("expires_at", 0) - 60 > time.time():
            return tok["access_token"]
        if not tok.get("refresh_token"):
            raise MailError("expired")
        async with aiohttp.ClientSession(timeout=TIMEOUT) as http:
            r = await http.post(GOOGLE_TOKEN, data={
                "client_id": self.settings.google_client_id,
                "client_secret": self.settings.google_client_secret.get_secret_value(),
                "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
            if r.status != 200:
                raise MailError("expired")
            new = await r.json()
        tok.update(access_token=new["access_token"], expires_at=time.time() + int(new.get("expires_in", 3600)))
        store().save_mail(user_key, acct["provider"], acct["address"], tok)
        return tok["access_token"]

    async def _gmail(self, user_key: str, method: str, path: str, **kw: Any) -> Any:
        token = await self._token(user_key)
        async with aiohttp.ClientSession(timeout=TIMEOUT) as http:
            r = await http.request(method, GMAIL + path, headers={"Authorization": f"Bearer {token}"}, **kw)
            if r.status == 401:
                raise MailError("expired")
            if r.status >= 300:
                log_event(log, logging.WARNING, action="gmail_api", path=path.split("?")[0], status=r.status)
                raise MailError("api_error")
            return await r.json()

    def _fail(self, exc: MailError) -> web.Response:
        messages = {"not_connected": "Connect your Gmail account in Settings → Email first.",
                    "expired": "Your Gmail connection expired. Please reconnect it in Settings → Email.",
                    "api_error": "Gmail didn't respond as expected. Please try again."}
        return web.json_response({"error": messages.get(str(exc), "Mail error."), "code": str(exc)},
                                 status=409 if str(exc) != "api_error" else 502)

    # ----------------------------------------------------------------- read
    async def messages(self, request: web.Request) -> web.Response:
        user = self._user(request)
        if not limiter.hit(f"mail-list:{user.key}", 30, 60):
            return web.json_response({"error": "Too many requests."}, status=429)
        try:
            listing = await self._gmail(user.key, "GET", "/messages?labelIds=INBOX&maxResults=20")
            ids = [m["id"] for m in listing.get("messages", [])]
            sem = asyncio.Semaphore(5)

            async def meta(mid: str) -> dict[str, Any]:
                async with sem:
                    m = await self._gmail(user.key, "GET", f"/messages/{mid}?format=metadata"
                                          "&metadataHeaders=From&metadataHeaders=Subject&metadataHeaders=Date")
                h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
                return {"id": mid, "from": h.get("from", ""), "subject": h.get("subject", "(no subject)"),
                        "date": h.get("date", ""), "snippet": html.unescape(m.get("snippet", "")),
                        "unread": "UNREAD" in m.get("labelIds", [])}

            items = await asyncio.gather(*(meta(i) for i in ids))
        except MailError as exc:
            return self._fail(exc)
        return web.json_response({"messages": items})

    async def message(self, request: web.Request) -> web.Response:
        user = self._user(request)
        mid = request.match_info["id"]
        if not re.fullmatch(r"[A-Za-z0-9]{6,40}", mid):
            raise web.HTTPBadRequest()
        try:
            m = await self._gmail(user.key, "GET", f"/messages/{mid}?format=full")
        except MailError as exc:
            return self._fail(exc)
        payload = m.get("payload", {})
        h = {x["name"].lower(): x["value"] for x in payload.get("headers", [])}
        return web.json_response({"id": mid, "thread": m.get("threadId"), "from": h.get("from", ""),
                                  "to": h.get("to", ""), "subject": h.get("subject", ""), "date": h.get("date", ""),
                                  "body": extract_text(payload)[:20000]})

    # ----------------------------------------------------------------- send
    async def send(self, request: web.Request) -> web.Response:
        user = self._user(request)
        body = await _json(request, limit=24_000)
        to = [a.strip() for a in str(body.get("to", "")).split(",") if a.strip()]
        subject = " ".join(str(body.get("subject", "")).split())[:200]
        text = str(body.get("body", ""))[:10_000]
        if not to or len(to) > 5 or not all(EMAIL_RE.match(a) for a in to):
            return web.json_response({"error": "Enter up to 5 valid email addresses."}, status=400)
        if not text.strip():
            return web.json_response({"error": "Write a message first."}, status=400)
        if store().mail_sends_today(user.key) >= MAX_SENDS_PER_DAY:
            return web.json_response({"error": "Daily sending limit reached for this demo."}, status=429)
        acct = store().get_mail(user.key)
        if not acct:
            return self._fail(MailError("not_connected"))
        try:
            thread_id, in_reply_to = None, None
            reply_to = str(body.get("reply_to", ""))
            if re.fullmatch(r"[A-Za-z0-9]{6,40}", reply_to):
                orig = await self._gmail(user.key, "GET", f"/messages/{reply_to}?format=metadata"
                                         "&metadataHeaders=Message-ID")
                thread_id = orig.get("threadId")
                in_reply_to = next((x["value"] for x in orig.get("payload", {}).get("headers", [])
                                    if x["name"].lower() == "message-id"), None)
            raw = build_mime(acct["address"], to, subject, text, in_reply_to)
            payload: dict[str, Any] = {"raw": raw}
            if thread_id:
                payload["threadId"] = thread_id
            sent = await self._gmail(user.key, "POST", "/messages/send", json=payload)
        except MailError as exc:
            return self._fail(exc)
        store().record_mail_send(user.key)
        log_event(log, action="mail_sent", user=mask_email(user.email), recipients=len(to))
        return web.json_response({"ok": True, "id": sent.get("id")})


def build_mime(sender: str, to: list[str], subject: str, text: str, in_reply_to: str | None = None) -> str:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject or "(no subject)"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(text)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def extract_text(payload: dict[str, Any]) -> str:
    """Best plain-text body from a Gmail payload (prefers text/plain; strips HTML otherwise)."""
    def walk(part: dict[str, Any]):
        yield part
        for p in part.get("parts", []) or []:
            yield from walk(p)

    def decode(part: dict[str, Any]) -> str:
        data = part.get("body", {}).get("data")
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace") if data else ""

    parts = list(walk(payload))
    for p in parts:
        if p.get("mimeType") == "text/plain" and p.get("body", {}).get("data"):
            return decode(p).strip()
    for p in parts:
        if p.get("mimeType") == "text/html" and p.get("body", {}).get("data"):
            raw = re.sub(r"(?is)<(script|style).*?</\1>", "", decode(p))
            raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", raw)
            return html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()
    return ""
