"""Measure the public SSR landing page on loopback with cold Chromium cache."""
import os
from pathlib import Path

from django.test import TransactionTestCase
from playwright.sync_api import sync_playwright

from scripts.staff_browser import local_https


class HomeBrowserTests(TransactionTestCase):
    def test_public_layout(self):
        with local_https() as origin, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH", "/usr/bin/chromium"))
            for width in (320, 360, 390, 768, 960, 1440):
                page = browser.new_page(ignore_https_errors=True, locale="ru-RU",
                                        viewport={"width": width, "height": 900})
                blocked = []

                def isolate(route):
                    if route.request.url.startswith(origin + "/"):
                        route.continue_()
                    else:
                        blocked.append(route.request.url)
                        route.abort()

                page.route("**/*", isolate)
                for path, name in (("/", "home"), ("/visit/", "visit")):
                    self.assertEqual(page.goto(origin + path, wait_until="networkidle").status, 200)
                    page.evaluate("document.fonts.ready")
                    self.assertTrue(page.evaluate("document.fonts.check('16px Onest')"))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertFalse(blocked)
                    if name == "home":
                        resources = page.evaluate("""() => [...performance.getEntriesByType('resource'),
                            ...performance.getEntriesByType('navigation')].map(e => e.encodedBodySize)""")
                        print(f"home {width}px: {sum(resources)} bytes")
                        for link in page.locator(".sunday a, .invitation a").all():
                            self.assertGreaterEqual(link.bounding_box()["height"], 44)
                        self.assertEqual(page.locator(".stories a").count(), 3)
                    if root := os.getenv("PUBLIC_SHOTS"):
                        page.screenshot(path=Path(root) / f"{name}-{width}.png", full_page=width >= 960)
                page.close()
            browser.close()
