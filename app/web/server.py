"""Web server: pages, sign-in, LiveKit tokens, live browser frames, the sample
CRM (with per-user imports), account and history, Gmail, the browser shortcut,
and the text/fallback conversations.

Security model:
  * Everything that can spend money (voice tokens, fallback and shortcut
    conversations) needs a signed-in user (or their personal shortcut token) and
    passes the limits: free minutes, concurrency cap, daily cap, session length.
  * API secrets never reach the browser; it gets a short-lived single-room token.
  * Cookie-authenticated POSTs must come from our own origin (CSRF). The
    shortcut API uses a Bearer token instead of cookies, so it's CORS-open and
    CSRF-exempt by design.
  * Strict security headers and a Content-Security-Policy on every page.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from datetime import timedelta
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlsplit

from aiohttp import web
from livekit import api

from app.config import Settings, get_settings
from app.demo import contacts_import, sample_data
from app.logging_setup import log_event, mask_email
from app.runtime import LimitError, limiter, registry
from app.storage import store
from app.web.auth import Auth, _json
from app.web.fallback import MIN_START_SECONDS, FallbackManager, WidgetManager
from app.web.mail import Mail
from app.web.shortcut import Shortcut

log = logging.getLogger("crm.web")
STATIC_DIR = Path(__file__).parent / "static"
Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]
WIDGET_PREFIX = "/api/widget/"
CORS_HEADERS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Authorization, Content-Type",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS", "Access-Control-Max-Age": "600",
                # Chrome's Private Network Access check: lets public sites reach a server running on
                # 127.0.0.1 during local testing (harmless once deployed on a public https URL).
                "Access-Control-Allow-Private-Network": "true"}


def _csp(settings: Settings) -> str:
    lk = urlsplit(settings.livekit_url).netloc if settings.livekit_url else "*.livekit.cloud"
    return "; ".join([
        "default-src 'self'",
        "script-src 'self' https://cdn.jsdelivr.net",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src 'self' data: blob: https://*.googleusercontent.com",
        "media-src 'self' blob: https:",
        f"connect-src 'self' wss://{lk} https://{lk} wss://*.livekit.cloud https://*.livekit.cloud",
        "frame-src https://www.youtube.com https://www.youtube-nocookie.com https://player.vimeo.com "
        "https://www.loom.com https://drive.google.com",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self' https://accounts.google.com",
        "object-src 'none'",
    ])


def create_app(settings: Settings, *, llm_factory=None, warm_browser: bool = True) -> web.Application:
    auth = Auth(settings)
    fallback = FallbackManager(settings, auth, llm_factory=llm_factory, warm_browser=warm_browser)
    widget = WidgetManager(settings, auth, llm_factory=llm_factory)
    mail = Mail(settings, auth)
    shortcut = Shortcut(settings, auth)
    csp = _csp(settings)

    @web.middleware
    async def security(request: web.Request, handler: Handler) -> web.StreamResponse:
        is_widget_api = request.path.startswith(WIDGET_PREFIX)
        if is_widget_api:
            if request.method == "OPTIONS":
                return web.Response(status=204, headers=CORS_HEADERS)
            if not limiter.hit(f"widget:{request.remote}", 120, 60):
                return web.json_response({"error": "Too many requests."}, status=429, headers=CORS_HEADERS)
        elif request.method in ("POST", "PUT", "DELETE", "PATCH"):
            origin = request.headers.get("Origin")
            expected = {f"{request.scheme}://{request.host}"}
            if settings.public_base_url:
                expected.add(settings.public_base_url)
            if not origin or origin not in expected:
                log_event(log, logging.WARNING, action="csrf_block", path=request.path)
                return web.json_response({"error": "Cross-site request blocked."}, status=403)
            if not limiter.hit(f"post:{request.remote}", 60, 60):
                return web.json_response({"error": "Too many requests."}, status=429)
        try:
            resp = await handler(request)
        except web.HTTPException as exc:
            if not is_widget_api:
                raise
            exc.headers.update(CORS_HEADERS)
            raise
        if is_widget_api:
            resp.headers.update(CORS_HEADERS)
            return resp
        resp.headers.setdefault("Content-Security-Policy", csp)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "microphone=(self), camera=(), geolocation=()")
        if settings.secure_cookies:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    def page(name: str, *, requires_login: bool = False) -> Handler:
        async def handler(request: web.Request) -> web.StreamResponse:
            if requires_login and not auth.current_user(request):
                raise web.HTTPFound("/login")
            if name == "login.html" and auth.current_user(request) and not settings.dev_auth_bypass:
                raise web.HTTPFound("/app")
            return web.FileResponse(STATIC_DIR / name, headers={"Cache-Control": "no-cache"})
        return handler

    def require_user(request: web.Request):
        user = auth.current_user(request)
        if not user:
            raise web.HTTPUnauthorized(text='{"error":"Please sign in."}', content_type="application/json")
        store().upsert_user(user.email, user.name, user.provider)
        return user

    async def config(_: web.Request) -> web.Response:
        return web.json_response({
            "espocrm_url": settings.espocrm_url,
            "contact_email": settings.contact_email,
            "build_video_url": settings.build_video_url
            or ("/static/media/build.mp4" if (STATIC_DIR / "media" / "build.mp4").exists() else ""),
            "voice_ready": not settings.missing_voice_settings(),
            "fallback_ready": not settings.missing_llm_settings(),
            "mail_available": mail.available,
            "free_minutes": settings.free_minutes,
            "limits": {"session_s": settings.max_session_seconds, "idle_nudge_s": settings.idle_nudge_seconds,
                       "idle_end_s": settings.idle_end_seconds},
        })

    async def token(request: web.Request) -> web.Response:
        user = require_user(request)
        if settings.missing_voice_settings():
            return web.json_response({"error": "Realtime voice isn't configured.", "fallback": True}, status=503)
        quota = store().quota(user.key)
        if quota["remaining_s"] < MIN_START_SECONDS:
            return web.json_response({"error": "You've used your free minutes.", "upgrade": True, "quota": quota},
                                     status=402)
        try:
            record = registry().reserve(user.key, "voice", allowed_s=quota["remaining_s"])
        except LimitError as exc:
            return web.json_response({"error": exc.message}, status=429, headers={"Retry-After": str(exc.retry_after)})
        identity = "user-" + hashlib.sha256(user.key.encode()).hexdigest()[:10]
        jwt = (
            api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret.get_secret_value())
            .with_identity(identity)
            .with_name(user.name or "You")
            .with_ttl(timedelta(minutes=10))
            .with_grants(api.VideoGrants(room_join=True, room=record.room, can_publish=True, can_subscribe=True,
                                         can_publish_data=True))
            .to_jwt()
        )
        log_event(log, action="token_issued", room=record.room, user=mask_email(user.email))
        return web.json_response({"url": settings.livekit_url, "token": jwt, "room": record.room,
                                  "limit_s": record.allowed_s, "quota": quota})

    async def frame(request: web.Request) -> web.Response:
        user = require_user(request)
        room = request.match_info["room"]
        record = registry().get(room)
        if not record or record.user != user.key:
            raise web.HTTPNotFound()
        latest = registry().get_frame(room)
        if not latest:
            raise web.HTTPNoContent()
        seq, jpeg = latest
        return web.Response(body=jpeg, content_type="image/jpeg",
                            headers={"Cache-Control": "no-store", "X-Frame-Seq": str(seq)})

    # ------------------------------------------------------------ sample CRM
    async def crm_data(request: web.Request) -> web.Response:
        user = require_user(request)
        d = sample_data.dataset()
        extra = store().list_contacts(user.key)
        return web.json_response({
            **{k: d[k] for k in ("company_name", "user", "team", "companies", "deals", "tasks", "inbox",
                                 "automations", "revenue_weeks", "revenue_months", "activity", "stages",
                                 "monthly_target")},
            "contacts": extra + d["contacts"],
            "overview": sample_data.overview(extra), "forecast": sample_data.forecast(),
            "pipeline": sample_data.pipeline_by_stage(), "sources": sample_data.lead_sources(),
        }, headers={"Cache-Control": "no-store"})

    async def add_contacts(request: web.Request) -> web.Response:
        """CSV import and quick-add. Re-validates everything the browser sends."""
        user = require_user(request)
        if not limiter.hit(f"import:{user.key}", 20, 3600):
            return web.json_response({"error": "Too many imports. Try again later."}, status=429)
        body = await _json(request, limit=1_500_000)
        rows = body.get("contacts")
        if not isinstance(rows, list) or not rows:
            return web.json_response({"error": "No contacts to import."}, status=400)
        existing = {c["email"].lower() for c in sample_data.all_contacts(store().list_contacts(user.key))}
        owner = sample_data.CURRENT_USER["name"]
        result = contacts_import.prepare(rows, existing, owner)
        stored = store().add_contacts(user.key, result["contacts"])
        skipped = result["skipped"]
        if stored < len(result["contacts"]):
            skipped.append({"row": 0, "reason": f"limit of {5000} imported contacts per account reached"})
        log_event(log, action="contacts_import", user=mask_email(user.email), added=stored, skipped=len(skipped))
        return web.json_response({"added": stored, "contacts": result["contacts"][:stored],
                                  "skipped": skipped[:200], "skipped_count": len(skipped)})

    async def clear_contacts(request: web.Request) -> web.Response:
        user = require_user(request)
        store().clear_contacts(user.key)
        return web.json_response({"ok": True})

    # ------------------------------------------------------ account / history
    def is_admin(user) -> bool:
        return user.key in settings.admin_emails

    async def account(request: web.Request) -> web.Response:
        user = require_user(request)
        return web.json_response({"email": user.email, "name": user.name, "provider": user.provider,
                                  "quota": store().quota(user.key), "free_minutes": settings.free_minutes,
                                  "contact_email": settings.contact_email, "is_admin": is_admin(user),
                                  "imported_contacts": len(store().list_contacts(user.key))})

    # Admin (ADMIN_EMAILS only): usage and granting minutes from the web UI, because a
    # Cloud Run container has no shell to run `run.py --grant` in.
    async def admin_usage(request: web.Request) -> web.Response:
        user = require_user(request)
        if not is_admin(user):
            raise web.HTTPForbidden()
        rows = []
        for r in store().usage_report():
            q = store().quota(r["email"])
            rows.append({"email": r["email"], "used_min": round(r["used"] / 60, 1), "conversations": r["convs"],
                         "limit_min": None if q["unlimited"] else round(q["limit_s"] / 60, 1)})
        return web.json_response({"users": rows})

    async def admin_grant(request: web.Request) -> web.Response:
        user = require_user(request)
        if not is_admin(user):
            raise web.HTTPForbidden()
        body = await _json(request)
        email = str(body.get("email", "")).strip().lower()
        try:
            minutes = float(body.get("minutes", 0))
        except (TypeError, ValueError):
            minutes = 0
        if "@" not in email or not 0 < minutes <= 600:
            return web.json_response({"error": "Enter an email and 1–600 minutes."}, status=400)
        store().grant_minutes(email, minutes)
        log_event(log, action="admin_grant", by=mask_email(user.email), to=mask_email(email), minutes=minutes)
        return web.json_response({"ok": True, "quota": store().quota(email)})

    async def history(request: web.Request) -> web.Response:
        user = require_user(request)
        return web.json_response({"conversations": store().history(user.key, limit=30)})

    async def delete_history(request: web.Request) -> web.Response:
        user = require_user(request)
        store().delete_history(user.key)
        log_event(log, action="history_deleted", user=mask_email(user.email))
        return web.json_response({"ok": True})

    async def on_shutdown(_: web.Application) -> None:
        await fallback.close_all()
        await widget.close_all()

    store()  # open (and if needed create) the database at startup
    app = web.Application(middlewares=[security], client_max_size=2 * 1024 * 1024)
    app.router.add_get("/", page("welcome.html"))
    app.router.add_get("/login", page("login.html"))
    app.router.add_get("/app", page("app.html", requires_login=True))
    app.router.add_get("/build", page("build.html"))
    app.router.add_get("/shortcut", page("shortcut.html", requires_login=True))
    # /health works on every host. Cloud Run answers /healthz itself (a reserved path),
    # so requests there never reach the app.
    for path in ("/health", "/healthz"):
        app.router.add_get(path, lambda _: web.json_response({"ok": True}))
    app.router.add_get("/api/config", config)
    app.router.add_get("/api/me", auth.me)
    app.router.add_get("/api/account", account)
    app.router.add_get("/api/admin/usage", admin_usage)
    app.router.add_post("/api/admin/grant", admin_grant)
    app.router.add_get("/api/history", history)
    app.router.add_post("/api/history/delete", delete_history)
    app.router.add_post("/api/token", token)
    app.router.add_get("/api/frames/{room}", frame)
    app.router.add_get("/api/crm", crm_data)
    app.router.add_post("/api/crm/contacts", add_contacts)
    app.router.add_post("/api/crm/contacts/clear", clear_contacts)
    app.router.add_get("/auth/google", auth.google_start)
    app.router.add_get("/auth/google/callback", auth.google_callback)
    app.router.add_post("/auth/email/start", auth.email_start)
    app.router.add_post("/auth/email/verify", auth.email_verify)
    app.router.add_get("/auth/logout", auth.logout)
    app.router.add_routes(fallback.routes())
    app.router.add_routes(widget.routes())
    app.router.add_route("OPTIONS", WIDGET_PREFIX + "{tail:.*}", lambda _: web.Response(status=204))
    app.router.add_routes(mail.routes())
    app.router.add_routes(shortcut.routes())
    app.router.add_static("/static/", STATIC_DIR)
    app.on_shutdown.append(on_shutdown)
    app["fallback"] = fallback
    app["widget"] = widget
    return app


async def _serve(settings: Settings, ready: threading.Event | None = None) -> None:
    runner = web.AppRunner(create_app(settings), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, settings.web_host, settings.web_port).start()
    log_event(log, action="web_ui", url=f"http://{settings.web_host}:{settings.web_port}",
              auth="dev-bypass" if settings.dev_auth_bypass else "required")
    if ready:
        ready.set()
    await asyncio.Event().wait()


def start_in_thread(settings: Settings) -> threading.Thread:
    """Run the web server on its own event loop next to the agent worker."""
    ready = threading.Event()
    thread = threading.Thread(target=lambda: asyncio.run(_serve(settings, ready)), name="web-ui", daemon=True)
    thread.start()
    ready.wait(timeout=10)
    return thread


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(_serve(get_settings()))
