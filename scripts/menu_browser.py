"""Isolated navigation checks using the loopback HTTPS fixture."""
import os
from django.test import TransactionTestCase,override_settings
from playwright.sync_api import sync_playwright
from apps.accounts.tests import SANDBOX
from scripts.staff_browser import local_https


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class MenuTests(TransactionTestCase):
    def test_navigation(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.church.models import Location
        from apps.events.services import create_one_off
        now = timezone.now()
        hall = Location.objects.create(name="Зал", public_address="Красноярск, ул. Бограда, 134",
                                       approved=True, verified_at=now)
        create_one_off(slug="service", title="Богослужение", status="published", is_main_service=True,
                       default_location=hall, starts_at=now+timedelta(days=1), ends_at=now+timedelta(days=2))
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
                    visible=page.locator(".site-nav > a:visible, .desktop-sections summary:visible")
                    self.assertEqual(visible.count(),5)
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
                page.goto(origin+"/")
                page.locator(".welcome-visit a").click()
                page.wait_for_url(origin+"/visit/")
                page.go_back()
                self.assertIn("rtext=~", page.locator("#home-service .address-tools a").get_attribute("href"))
                button = page.locator("#home-service .copy-address")
                self.assertEqual(button.is_visible(), scripts)
                if scripts:
                    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
                    button.click()
                    page.get_by_text("Адрес скопирован").wait_for()
                    self.assertEqual(page.evaluate("navigator.clipboard.readText()"), page.locator("#home-service .address-text").inner_text())
                    page.evaluate("Object.defineProperty(navigator,'clipboard',{value:undefined})")
                    button.click()
                    page.get_by_text("Скопируйте выделенный адрес вручную").wait_for()
                    self.assertEqual(page.evaluate("window.getSelection().toString()"), "Красноярск, ул. Бограда, 134")
                page.goto(origin+"/tickets/")
                self.assertEqual(page.locator(".site-nav").count(),0)
                page.close()
            browser.close()
