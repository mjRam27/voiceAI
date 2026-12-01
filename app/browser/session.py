"""A long-lived Playwright browser session shared by one conversation."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from app.browser import selectors as sel
from app.config import Settings
from app.errors import BrowserNavigationError, CRMUnavailableError
from app.logging_setup import log_event, timed

log = logging.getLogger("crm.browser")


class BrowserSession:
    def __init__(self, settings: Settings, *, headless: bool | None = None):
        self.settings = settings
        self.headless = settings.headless if headless is None else headless
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._crashed = False
        # A background warm-up and a contact creation may ask for the page at the same time;
        # this keeps them from launching two browsers.
        self._lock = asyncio.Lock()
        self._warm_task: asyncio.Task | None = None

    def warm_up(self) -> None:
        """Start the browser and log in, in the background (e.g. while the user is still
        giving contact details), so it's ready by the time they confirm."""
        if self._warm_task is None or self._warm_task.done():
            self._warm_task = asyncio.create_task(self._warm())

    async def _warm(self) -> None:
        try:
            await self.ensure_logged_in()
        except Exception as exc:  # the real attempt will retry and report properly
            log_event(log, logging.WARNING, action="browser_warm_up", status="failed", error=type(exc).__name__)

    async def start(self) -> None:
        with timed(log, "browser_start", headless=self.headless):
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=self.headless,
                slow_mo=0 if self.headless else self.settings.slow_mo_ms,
                args=["--window-size=1320,900"],
            )
            await self._new_page()
            await self._login_if_needed()

    async def _new_page(self) -> None:
        assert self._browser is not None
        if self._context is not None:
            await _quietly(self._context.close())
        self._context = await self._browser.new_context(viewport={"width": 1300, "height": 800})
        self._context.set_default_timeout(self.settings.action_timeout_ms)
        self._page = await self._context.new_page()
        self._crashed = False
        self._page.on("crash", lambda _: self._mark_crashed())

    def _mark_crashed(self) -> None:
        self._crashed = True
        log_event(log, logging.ERROR, action="browser", status="crashed")

    async def page(self) -> Page:
        """The current page; transparently recovers from a crashed or closed page."""
        async with self._lock:
            return await self._page_unlocked()

    async def _page_unlocked(self) -> Page:
        if self._browser is None:
            await self.start()
        elif not self._browser.is_connected():
            log_event(log, logging.WARNING, action="browser", status="disconnected_restarting")
            await self.close()
            await self.start()
        elif self._page is None or self._page.is_closed() or self._crashed:
            log_event(log, logging.WARNING, action="browser", status="page_lost_recreating")
            await self._new_page()
            await self._login_if_needed()
        assert self._page is not None
        return self._page

    async def ensure_logged_in(self) -> None:
        """Start the browser if needed and make sure we're in the EspoCRM app.
        Also recovers from an expired session (EspoCRM shows the login form)."""
        async with self._lock:
            await self._page_unlocked()
            await self._login_if_needed()

    async def _login_if_needed(self) -> None:
        page = self._page
        assert page is not None
        shell = page.locator(sel.APP_SHELL).first
        if await shell.is_visible():
            return
        try:
            if not page.url.startswith(self.settings.base_url):
                await page.goto(self.settings.base_url, wait_until="domcontentloaded")
            await page.locator(f"{sel.LOGIN_FORM}:visible, {sel.APP_SHELL}").first.wait_for(state="visible")
        except PlaywrightTimeoutError as exc:
            raise CRMUnavailableError(f"EspoCRM did not load: {exc}") from exc
        except PlaywrightError as exc:
            raise CRMUnavailableError(f"Could not open {self.settings.base_url}: {exc}") from exc

        if await shell.is_visible():
            return

        with timed(log, "login"):
            await self._fill_credentials(page)
            await page.locator(sel.LOGIN_BUTTON).click()
            try:
                await shell.wait_for(state="visible")
            except PlaywrightTimeoutError as exc:
                raise BrowserNavigationError(
                    "Login did not complete", "I couldn't log in to EspoCRM."
                ) from exc

    async def _fill_credentials(self, page: Page) -> None:
        """The public demo pre-fills credentials. A private instance uses env vars."""
        username = self.settings.espocrm_username
        password = self.settings.espocrm_password.get_secret_value()
        user_field = page.locator(sel.LOGIN_USERNAME)
        if username and await user_field.evaluate("e => e.tagName") == "INPUT":
            await user_field.fill(username)
        pass_field = page.locator(sel.LOGIN_PASSWORD)
        if password and await pass_field.get_attribute("type") != "hidden":
            await pass_field.fill(password)

    @property
    def current_page(self) -> Page | None:
        """The page if the browser is already running; never starts it."""
        return self._page

    async def describe(self) -> dict[str, Any]:
        """Lightweight, structured screen state for the agent/UI."""
        if self._page is None or self._page.is_closed():
            return {"browser": "not_started"}
        try:
            return {"url": self._page.url, "title": await self._page.title()}
        except PlaywrightError:
            return {"browser": "unavailable"}

    async def close(self) -> None:
        for closer in (
            self._context.close() if self._context else None,
            self._browser.close() if self._browser else None,
            self._pw.stop() if self._pw else None,
        ):
            if closer is not None:
                await _quietly(closer)
        self._pw = self._browser = self._context = self._page = None
        log_event(log, action="browser_close", status="completed")


async def _quietly(awaitable: Any) -> None:
    try:
        await awaitable
    except Exception:
        pass
