"""Sign-in: Google (OAuth 2.0 authorization-code flow) or a 6-digit email code
sent with Resend. The result is a signed, HttpOnly session cookie.

No passwords are stored. Email codes are kept hashed, expire after 10 minutes,
allow 5 attempts, and sending is rate-limited per email and per IP.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from app.config import Settings
from app.logging_setup import log_event, mask_email
from app.runtime import limiter
from app.storage import store

log = logging.getLogger("crm.auth")

COOKIE = "mva_session"
SESSION_TTL = 7 * 24 * 3600
CODE_TTL = 600
CODE_ATTEMPTS = 5
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$")
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
RESEND_URL = "https://api.resend.com/emails"


@dataclass
class User:
    email: str
    name: str
    provider: str

    @property
    def key(self) -> str:
        return self.email.lower()


class Signer:
    """HMAC-SHA256 signed, expiring tokens: base64(json).base64(sig)."""

    def __init__(self, secret: str):
        self._key = secret.encode()

    def dumps(self, data: dict[str, Any], ttl: int) -> str:
        body = base64.urlsafe_b64encode(json.dumps({**data, "exp": int(time.time()) + ttl}).encode()).decode()
        return f"{body}.{self._sig(body)}"

    def loads(self, token: str) -> dict[str, Any] | None:
        try:
            body, sig = token.rsplit(".", 1)
        except ValueError:
            return None
        if not hmac.compare_digest(sig, self._sig(body)):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(body.encode()))
        except (ValueError, json.JSONDecodeError):
            return None
        return data if data.get("exp", 0) > time.time() else None

    def _sig(self, body: str) -> str:
        return base64.urlsafe_b64encode(hmac.new(self._key, body.encode(), hashlib.sha256).digest()).decode().rstrip("=")


class Auth:
    def __init__(self, settings: Settings):
        self.settings = settings
        secret = settings.session_secret.get_secret_value()
        if not secret:
            secret = secrets.token_urlsafe(32)
            log.warning("SESSION_SECRET not set: using a random one, so sign-ins reset on restart")
        self.signer = Signer(secret)
        self._codes: dict[str, tuple[str, float, int]] = {}  # email -> (hash, expires, attempts_left)

    # ------------------------------------------------------------ sessions
    def current_user(self, request: web.Request) -> User | None:
        if self.settings.dev_auth_bypass:
            return User(email="dev@localhost", name="Local developer", provider="dev")
        data = self.signer.loads(request.cookies.get(COOKIE, ""))
        if not data:
            return None
        return User(email=data["email"], name=data.get("name", ""), provider=data.get("p", ""))

    def _login(self, response: web.StreamResponse, user: User) -> None:
        store().upsert_user(user.email, user.name, user.provider)
        token = self.signer.dumps({"email": user.email, "name": user.name, "p": user.provider}, SESSION_TTL)
        response.set_cookie(COOKIE, token, max_age=SESSION_TTL, httponly=True, samesite="Lax",
                            secure=self.settings.secure_cookies, path="/")
        log_event(log, action="login", provider=user.provider, user=mask_email(user.email))

    def _allowed(self, email: str) -> bool:
        allow = self.settings.allowed_emails
        return not allow or email.lower() in allow or ("@" + email.split("@")[-1].lower()) in allow

    def _base_url(self, request: web.Request) -> str:
        return self.settings.public_base_url or f"{request.scheme}://{request.host}"

    # --------------------------------------------------------------- google
    async def google_start(self, request: web.Request) -> web.Response:
        if not self.settings.google_enabled:
            raise web.HTTPNotFound()
        state = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        params = {
            "client_id": self.settings.google_client_id,
            "redirect_uri": self._base_url(request) + "/auth/google/callback",
            "response_type": "code", "scope": "openid email profile", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account",
        }
        resp = web.HTTPFound(f"{GOOGLE_AUTH}?{urlencode(params)}")
        resp.set_cookie("mva_oauth", self.signer.dumps({"s": state, "v": verifier}, 600), max_age=600,
                        httponly=True, samesite="Lax", secure=self.settings.secure_cookies, path="/auth")
        return resp

    async def google_callback(self, request: web.Request) -> web.Response:
        pending = self.signer.loads(request.cookies.get("mva_oauth", ""))
        code, state = request.query.get("code"), request.query.get("state")
        if not pending or not code or not state or not hmac.compare_digest(state, pending["s"]):
            return web.HTTPFound("/login?error=google_state")
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
            token_resp = await http.post(GOOGLE_TOKEN, data={
                "code": code, "client_id": self.settings.google_client_id,
                "client_secret": self.settings.google_client_secret.get_secret_value(),
                "redirect_uri": self._base_url(request) + "/auth/google/callback",
                "grant_type": "authorization_code", "code_verifier": pending["v"],
            })
            if token_resp.status != 200:
                log_event(log, logging.WARNING, action="google_token", status=token_resp.status)
                return web.HTTPFound("/login?error=google_token")
            access = (await token_resp.json()).get("access_token")
            info_resp = await http.get(GOOGLE_USERINFO, headers={"Authorization": f"Bearer {access}"})
            info = await info_resp.json() if info_resp.status == 200 else {}
        email = info.get("email", "")
        if not email or not info.get("email_verified"):
            return web.HTTPFound("/login?error=google_email")
        if not self._allowed(email):
            return web.HTTPFound("/login?error=not_allowed")
        resp = web.HTTPFound("/app")
        resp.del_cookie("mva_oauth", path="/auth")
        self._login(resp, User(email=email, name=info.get("name", ""), provider="google"))
        return resp

    # ---------------------------------------------------------- email codes
    async def email_start(self, request: web.Request) -> web.Response:
        if not self.settings.email_login_enabled:
            return web.json_response({"error": "Email sign-in isn't configured."}, status=404)
        body = await _json(request)
        email = str(body.get("email", "")).strip().lower()
        if not EMAIL_RE.match(email):
            return web.json_response({"error": "Please enter a valid email address."}, status=400)
        ip = request.remote or "?"
        if not (limiter.hit(f"code:{email}", 3, 600) and limiter.hit(f"codeip:{ip}", 10, 3600)):
            return web.json_response({"error": "Too many codes requested. Try again in a few minutes."}, status=429)
        if not self._allowed(email):
            # Same response as success: don't reveal who is on the allowlist.
            return web.json_response({"ok": True})
        code = f"{secrets.randbelow(1_000_000):06d}"
        self._codes[email] = (_hash(code), time.time() + CODE_TTL, CODE_ATTEMPTS)
        ok = await self._send_code(email, code)
        if not ok:
            return web.json_response({"error": "We couldn't send the email. Please try Google sign-in."}, status=502)
        return web.json_response({"ok": True})

    async def email_verify(self, request: web.Request) -> web.Response:
        body = await _json(request)
        email = str(body.get("email", "")).strip().lower()
        code = re.sub(r"\D", "", str(body.get("code", "")))
        entry = self._codes.get(email)
        if not entry or entry[1] < time.time():
            self._codes.pop(email, None)
            return web.json_response({"error": "That code has expired. Request a new one."}, status=400)
        digest, expires, attempts = entry
        if not hmac.compare_digest(digest, _hash(code)):
            attempts -= 1
            if attempts <= 0:
                self._codes.pop(email, None)
                return web.json_response({"error": "Too many wrong codes. Request a new one."}, status=400)
            self._codes[email] = (digest, expires, attempts)
            return web.json_response({"error": "That code isn't right."}, status=400)
        self._codes.pop(email, None)
        resp = web.json_response({"ok": True, "next": "/app"})
        self._login(resp, User(email=email, name=email.split("@")[0], provider="email"))
        return resp

    async def _send_code(self, email: str, code: str) -> bool:
        html = (f"<p>Your sign-in code for Manoj's Voice Agents is:</p>"
                f"<p style='font-size:28px;font-weight:700;letter-spacing:6px'>{code}</p>"
                f"<p>It expires in 10 minutes. If you didn't ask for it, ignore this email.</p>")
        payload = {"from": self.settings.resend_from, "to": [email], "subject": f"Your sign-in code: {code}",
                   "html": html, "text": f"Your sign-in code is {code}. It expires in 10 minutes."}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
                r = await http.post(RESEND_URL, json=payload, headers={
                    "Authorization": f"Bearer {self.settings.resend_api_key.get_secret_value()}"})
                if r.status >= 300:
                    log_event(log, logging.WARNING, action="resend_send", status=r.status)
                    return False
        except aiohttp.ClientError as exc:
            log_event(log, logging.WARNING, action="resend_send", error=type(exc).__name__)
            return False
        log_event(log, action="code_sent", user=mask_email(email))
        return True

    async def logout(self, request: web.Request) -> web.Response:
        resp = web.HTTPFound("/")
        resp.del_cookie(COOKIE, path="/")
        return resp

    async def me(self, request: web.Request) -> web.Response:
        user = self.current_user(request)
        return web.json_response({
            "user": {"email": user.email, "name": user.name, "provider": user.provider} if user else None,
            "providers": {"google": self.settings.google_enabled, "email": self.settings.email_login_enabled,
                          "dev": self.settings.dev_auth_bypass},
        })


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


async def _json(request: web.Request, limit: int = 4096) -> dict[str, Any]:
    if request.content_length and request.content_length > limit:
        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
    try:
        data = await request.json()
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
