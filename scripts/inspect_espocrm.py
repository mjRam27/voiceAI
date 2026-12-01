"""Check that every selector in app/browser/selectors.py still matches the live
EspoCRM UI. Read-only: it opens the create form but never clicks Save.

    python scripts/inspect_espocrm.py            # headless
    python scripts/inspect_espocrm.py --headed   # watch it
    python scripts/inspect_espocrm.py --dump     # also print the form's field inventory

Run this first if the public demo changes and automation starts failing.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.async_api import Page, async_playwright  # noqa: E402

from app.browser import selectors as sel  # noqa: E402
from app.config import get_settings  # noqa: E402

FIELD_INVENTORY_JS = """() => [...document.querySelectorAll('.record .cell[data-name]')]
  .filter(c => c.offsetParent)
  .map(c => ({field: c.dataset.name,
              label: (c.querySelector('label') || {}).innerText || '',
              inputs: [...c.querySelectorAll('input,select,textarea')].filter(i => i.offsetParent)
                        .map(i => i.getAttribute('data-name') || i.className).join(' | ')}))"""


async def check(page: Page, name: str, selector: str, results: list[tuple[str, str, str]]) -> bool:
    loc = page.locator(selector)
    count = await loc.count()
    visible = count > 0 and await loc.first.is_visible()
    results.append((name, f"{count} match{'es' if count != 1 else ''}", "visible" if visible else "NOT visible"))
    return visible


async def main(headed: bool, dump: bool) -> int:
    settings = get_settings()
    results: list[tuple[str, str, str]] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=not headed, slow_mo=150 if headed else 0)
        page = await browser.new_page(viewport={"width": 1300, "height": 800})
        page.set_default_timeout(15_000)

        await page.goto(settings.base_url, wait_until="domcontentloaded")
        await page.locator(f"{sel.LOGIN_FORM}:visible, {sel.APP_SHELL}").first.wait_for()
        if await check(page, "login form", sel.LOGIN_FORM, results):
            await check(page, "login button", sel.LOGIN_BUTTON, results)
            await page.locator(sel.LOGIN_BUTTON).click()
        await page.locator(sel.APP_SHELL).first.wait_for()
        await check(page, "app shell (logged in)", sel.APP_SHELL, results)
        await check(page, "Contacts nav link", sel.NAV_CONTACTS, results)

        await page.locator(sel.NAV_CONTACTS).click()
        await page.locator(sel.CREATE_CONTACT_BUTTON).wait_for()
        await check(page, "Create Contact button", sel.CREATE_CONTACT_BUTTON, results)

        await page.locator(sel.CREATE_CONTACT_BUTTON).click()
        await page.locator(sel.FIELD_FIRST_NAME).wait_for()
        for name, selector in [
            ("First Name input", sel.FIELD_FIRST_NAME),
            ("Last Name input", sel.FIELD_LAST_NAME),
            ("Email input", sel.FIELD_EMAIL),
            ("Save button", sel.SAVE_BUTTON),
            ("Cancel button", sel.CANCEL_BUTTON),
        ]:
            await check(page, name, selector, results)

        if dump:
            print("\nCreate-form field inventory:")
            for row in await page.evaluate(FIELD_INVENTORY_JS):
                print(f"  {row['field']:<20} {row['label']!r:<22} {row['inputs']}")

        await page.locator(sel.CANCEL_BUTTON).click()  # leave without saving
        await browser.close()

    print("\nSelector check against", settings.base_url)
    width = max(len(r[0]) for r in results)
    failed = 0
    for name, count, vis in results:
        ok = vis == "visible"
        failed += not ok
        print(f"  {'OK ' if ok else 'BAD'}  {name:<{width}}  {count:<11} {vis}")
    print("\nAll selectors resolved." if not failed else f"\n{failed} selector(s) need attention.")
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--dump", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.headed, args.dump)))
