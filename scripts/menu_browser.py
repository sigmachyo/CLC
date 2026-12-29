"""Isolated navigation checks using the loopback HTTPS fixture."""
import os
from django.test import TransactionTestCase,override_settings
from playwright.sync_api import sync_playwright
from apps.accounts.tests import SANDBOX
from scripts.staff_browser import local_https


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class MenuTests(TransactionTestCase):
    def test_navigation(self):
        with local_https() as origin,sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH","/usr/bin/chromium"))
            for scripts in (True,False):
                page=browser.new_page(ignore_https_errors=True,java_script_enabled=scripts)
                page.set_default_timeout(5000)
                page.route("**/*",lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                page.goto(origin+"/")
                for width,height in [(320,568),(390,844),(768,540),(1024,768),(1440,900)]:
                    page.set_viewport_size(dict(width=width,height=height))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    page.locator(".wordmark").click(trial=True)
                    visible=page.locator(".site-nav a:visible")
                    self.assertEqual(visible.count(),5 if width<960 else 4)
                    for link in visible.all():
                        self.assertGreaterEqual(link.bounding_box()["height"],44)
                    page.locator("#menu-trigger").click()
                    page.locator(".menu-close").wait_for()
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    if scripts:
                        page.keyboard.press("Escape")
                        page.locator("#site-menu").wait_for(state="hidden")
                        page.locator("#menu-trigger:focus").wait_for()
                    else:
                        page.locator(".menu-close").click()
                        page.locator("#site-menu").wait_for(state="hidden")
                page.locator("#menu-trigger").click()
                page.locator('#site-menu a[href="/home-meet/"]').click()
                page.wait_for_url(origin+"/home-meet/")
                page.goto(origin+"/tickets/")
                self.assertEqual(page.locator(".site-nav").count(),0)
                page.close()
            browser.close()
