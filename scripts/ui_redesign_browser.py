"""Loopback-only viewport smoke test. Uses isolated Django test database.
Run: CHROMIUM_PATH=/path/to/chromium python manage.py test scripts.ui_redesign_browser
Optional UI_SHOTS=/path/to/empty/directory records public screenshots.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from apps.accounts.tests import SANDBOX
from scripts.staff_browser import local_https


@override_settings(**SANDBOX, DEBUG=True, LOCAL_PRESENTATION=True,
                   ENABLE_REGISTRATION_SANDBOX=True, ENABLE_FINANCE_SANDBOX=True)
class RedesignBrowserTests(TransactionTestCase):
    def test_public_and_guest_layouts(self):
        from showcase import load_public_examples
        from apps.content.showcase_import import import_showcase
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(EDITORIAL_STORAGE=Path(root)))
        pages = ("home", "events", "live", "library", "about", "visit", "alpha",
                 "groups", "ministries", "places", "regions", "verse", "search",
                 "prayer_wall", "policies", "account_login", "account_signup", "guest_tickets")
        with local_https() as origin, sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.getenv("CHROMIUM_PATH", "/usr/bin/chromium"),
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            page = browser.new_page(ignore_https_errors=True, locale="ru-RU")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route(lambda url: not url.startswith(origin + "/"), lambda route: route.abort())
            # Empty database, mobile navigation and real SSR forms.
            page.set_viewport_size({"width": 320, "height": 720})
            for name in pages:
                self.check_page(page, origin, name, 320)
            # Original project fixture only; no external calls or actual payments.
            def seed():
                try:
                    load_public_examples()
                    import_showcase()
                finally:
                    connections.close_all()
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(seed).result()
            for width in (320, 390, 768, 1024, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                for name in pages:
                    self.check_page(page, origin, name, width)
                    if os.getenv("UI_SHOTS") and width in (390, 1440) and name in {
                        "home", "events", "library", "live", "visit", "ministries", "guest_tickets"
                    }:
                        page.screenshot(path=Path(os.environ["UI_SHOTS"]) / f"{name}-{width}.png",
                                        full_page=False)
                page.goto(origin + reverse("home"))
                trigger = page.locator("#menu-trigger")
                trigger.click()
                page.locator(".menu-close").wait_for()
                expect(trigger).to_have_attribute("aria-expanded", "true")
                self.assertTrue(page.evaluate("document.querySelector('main').inert"))
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                page.keyboard.press("Escape")
                expect(trigger).to_have_attribute("aria-expanded", "false")
                expect(trigger).to_be_focused()
                self.assertEqual(trigger.get_attribute("aria-expanded"), "false")
                self.assertTrue(trigger.evaluate("el => el === document.activeElement"))

            page.reload()
            group = page.locator(".desktop-sections details").filter(has_text="Мероприятия и афиша")
            group.locator("summary").click()
            expect(group.get_by_role("link", name="Календарь")).to_be_visible()
            page.keyboard.press("Escape")
            expect(group.get_by_role("link", name="Календарь")).to_be_hidden()
            rail = page.get_by_role("navigation", name="Разделы главной страницы")
            expect(rail).to_be_visible()
            expect(rail.get_by_role("link", name="Начало", exact=True)).to_have_attribute("aria-current", "location")
            service = rail.locator('a[href="#home-service"]')
            service.click()
            expect(service).to_have_attribute("aria-current", "location")
            expect(page.locator("#home-service [data-countdown]")).to_be_visible()
            header = page.locator(".site-header")
            expect(header).not_to_be_in_viewport()
            page.evaluate("window.scrollBy({top: -180, behavior: 'instant'})")
            expect(header).to_be_in_viewport()
            page.emulate_media(reduced_motion="reduce")
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            expect(rail.get_by_role("link", name="Контакты", exact=True)).to_have_attribute("aria-current", "location")
            expect(header).to_have_class("site-header")
            page.emulate_media(reduced_motion="no-preference")
            page.set_viewport_size({"width": 390, "height": 844})
            expect(rail).to_be_hidden()
            expect(page.get_by_role("navigation", name="Основная навигация")).to_be_in_viewport()
            page.locator(".month-toolbar").get_by_role("link", name="Следующий месяц").click()
            self.assertIn("calendar_month=", page.url)
            page.locator(".month-grid a").first.click()
            self.assertIn("span=1", page.url)
            expect(page.locator("#schedule")).to_be_visible()
            modes = page.get_by_role("navigation", name="Вид календаря")
            modes.get_by_role("link", name="Список").click()
            expect(page.locator(".month-grid")).to_have_count(0)
            modes.get_by_role("link", name="Календарь").click()
            expect(page.locator(".month-grid")).to_be_visible()
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertEqual(errors, [])
            page.close()
            # Verify non-JS navigation remains functional.
            nojs = browser.new_page(ignore_https_errors=True, java_script_enabled=False,
                                    viewport={"width": 390, "height": 844})
            nojs.goto(origin + reverse("home"))
            nojs.locator("#menu-trigger").click()
            nojs.locator(".menu-close").wait_for()
            nojs.locator(".menu-close").click()
            nojs.locator("#site-menu").wait_for(state="hidden")
            nojs.close()
            browser.close()

    def check_page(self, page, origin, name, width):
        response = page.goto(origin + reverse(name), wait_until="load")
        self.assertEqual(response.status, 200, (name, width))
        page.evaluate("document.fonts.load('16px Onest', 'Церковь')")
        self.assertEqual(page.locator("main h1").count(), 1, (name, width))
        overflow = page.evaluate("document.documentElement.scrollWidth > innerWidth")
        if overflow:
            nodes = page.locator("body *").evaluate_all("""nodes => nodes.filter(node =>
                node.getBoundingClientRect().right > innerWidth + 1
            ).map(node => [node.tagName, node.getAttribute('class')]).slice(0, 15)""")
            self.fail((name, width, "horizontal overflow", nodes))
        self.assertTrue(page.evaluate("document.fonts.check('16px Onest')"), (name, width))
        for button in page.locator(".site-nav a:visible, .quick-nav a:visible").all():
            self.assertGreaterEqual(button.bounding_box()["height"], 44, (name, width))
