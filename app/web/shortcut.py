"""The browser shortcut: a bookmarklet and a Chrome extension that open the
walkthrough agent on any website.

A personal token (shown once, stored hashed, revocable) authenticates the panel,
because a page on another site can't send our session cookie. The token can only
start walkthrough conversations, which count against the user's free minutes.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from aiohttp import web

from app.config import Settings
from app.runtime import limiter
from app.storage import store
from app.web.auth import Auth, _json

WIDGET_JS = Path(__file__).parent / "static" / "widget" / "widget.js"

BACKGROUND_JS = """\
// Clicking the toolbar icon opens (or closes) the walkthrough panel on the current tab.
chrome.action.onClicked.addListener(async (tab) => {
  if (!tab.id || !/^https?:/.test(tab.url || "")) return;
  await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["config.js", "widget.js"] });
});
"""


class Shortcut:
    def __init__(self, settings: Settings, auth: Auth):
        self.settings = settings
        self.auth = auth

    def routes(self) -> list[web.RouteDef]:
        return [web.get("/api/shortcut/status", self.status), web.post("/api/shortcut/token", self.create),
                web.post("/api/shortcut/revoke", self.revoke), web.post("/api/shortcut/extension", self.extension)]

    def _user(self, request: web.Request):
        user = self.auth.current_user(request)
        if not user:
            raise web.HTTPUnauthorized(text='{"error":"Please sign in."}', content_type="application/json")
        return user

    def _base(self, request: web.Request) -> str:
        return self.settings.public_base_url or f"{request.scheme}://{request.host}"

    async def status(self, request: web.Request) -> web.Response:
        user = self._user(request)
        return web.json_response({"active": store().has_widget_token(user.key), "base": self._base(request)})

    async def create(self, request: web.Request) -> web.Response:
        user = self._user(request)
        if not limiter.hit(f"shortcut:{user.key}", 5, 3600):
            return web.json_response({"error": "Too many new shortcuts. Try again later."}, status=429)
        token = store().create_widget_token(user.key)
        base = self._base(request)
        bookmarklet = ("javascript:(()=>{if(window.__mvaWidget){window.__mvaWidget.toggle();return}"
                       f"window.__MVA_CONFIG={{base:{json.dumps(base)},token:{json.dumps(token)}}};"
                       "var s=document.createElement('script');"
                       f"s.src={json.dumps(base + '/static/widget/widget.js')}+'?v='+Date.now();"
                       "document.documentElement.appendChild(s)})()")
        return web.json_response({"token": token, "bookmarklet": bookmarklet, "base": base})

    async def revoke(self, request: web.Request) -> web.Response:
        user = self._user(request)
        store().revoke_widget_tokens(user.key)
        return web.json_response({"ok": True})

    async def extension(self, request: web.Request) -> web.Response:
        """A ready-to-load Chrome extension (Load unpacked) with this user's token baked in."""
        user = self._user(request)
        body = await _json(request)
        token = str(body.get("token", ""))
        if store().widget_user(token) != user.key:
            return web.json_response({"error": "Create a shortcut first."}, status=400)
        base = self._base(request)
        manifest = {
            "manifest_version": 3, "name": "Manoj's Walkthrough Agent", "version": "1.0",
            "description": "Opens a voice walkthrough agent on the current page.",
            "action": {"default_title": "Walk me through this page"},
            "permissions": ["activeTab", "scripting"],
            "background": {"service_worker": "background.js"},
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("walkthrough-agent/manifest.json", json.dumps(manifest, indent=2))
            z.writestr("walkthrough-agent/background.js", BACKGROUND_JS)
            z.writestr("walkthrough-agent/config.js",
                       f"window.__MVA_CONFIG = {json.dumps({'base': base, 'token': token})};\n")
            z.writestr("walkthrough-agent/widget.js", WIDGET_JS.read_text(encoding="utf-8"))
            z.writestr("walkthrough-agent/README.txt",
                       "1. Unzip this folder.\n2. Open chrome://extensions and turn on Developer mode.\n"
                       "3. Click 'Load unpacked' and choose the walkthrough-agent folder.\n"
                       "4. On any website, click the extension's icon to open the agent.\n"
                       "The token inside is personal: don't share this folder. Revoke it from the Shortcut page.\n")
        return web.Response(body=buf.getvalue(), content_type="application/zip",
                            headers={"Content-Disposition": 'attachment; filename="walkthrough-agent.zip"'})
