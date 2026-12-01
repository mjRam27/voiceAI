"""Live view of the automated browser for the web UI.

When deployed, the EspoCRM browser runs headless on a server, so the user
can't see its window. While a contact is being created, we take a JPEG
screenshot every ~0.7 s and the UI shows it as a live view.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from playwright.async_api import Error as PlaywrightError

from app.browser.session import BrowserSession

log = logging.getLogger("crm.frames")

ACTIVE = {"executing", "saving", "verifying"}
DONE = {"completed", "cancelled", "failed", "ready", "collecting"}


class FrameStreamer:
    def __init__(self, browser: BrowserSession, put: Callable[[bytes], int],
                 notify: Callable[[int], None], interval: float = 0.7) -> None:
        self.browser = browser
        self._put = put
        self._notify = notify
        self.interval = interval
        self._task: asyncio.Task | None = None

    def on_workflow_event(self, kind: str, payload: dict[str, Any]) -> None:
        if kind != "state":
            return
        status = payload["state"]["status"]
        if status in ACTIVE:
            self.start()
        elif status in DONE:
            self.stop()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
        # One last frame so the view shows the final state (e.g. the saved record).
        asyncio.create_task(self._delayed_capture(0.8))

    async def _delayed_capture(self, delay: float) -> None:
        await asyncio.sleep(delay)
        await self.capture()

    async def _loop(self) -> None:
        while True:
            await self.capture()
            await asyncio.sleep(self.interval)

    async def capture(self) -> None:
        page = self.browser.current_page
        if page is None or page.is_closed():
            return
        try:
            jpeg = await page.screenshot(type="jpeg", quality=55, timeout=3000)
        except PlaywrightError:
            return
        self._notify(self._put(jpeg))
