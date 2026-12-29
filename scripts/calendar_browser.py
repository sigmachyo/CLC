"""Calendar navigation, synthetic meetings, no external traffic."""
import os
from datetime import datetime, time, timedelta
from pathlib import Path

from django.test import TransactionTestCase
from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.events.models import EventCategory
from apps.events.services import create_one_off
from scripts.staff_browser import local_https


class CalendarBrowserTests(TransactionTestCase):
    def test_round_trip(self):
        start = timezone.make_aware(datetime.combine(timezone.localdate() + timedelta(days=1), time(11)))
        category = EventCategory.objects.create(code="demo", label="Встречи")
        for i, title in enumerate(("Знакомство с церковью", "Встреча волонтёров")):
            create_one_off(slug=f"demo-{i}", title=title, category=category, status="published",
                           starts_at=start+timedelta(hours=3*i), ends_at=start+timedelta(hours=3*i+1),
                           online_description="Тестовая встреча")
        with local_https() as origin, sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH", "/usr/bin/chromium"))
            page = browser.new_page(ignore_https_errors=True, java_script_enabled=False)
            page.set_default_timeout(5000)
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
            for width in (320, 390, 768, 1440):
                page.set_viewport_size(dict(width=width, height=844 if width < 960 else 960))
                page.goto(origin+"/events/")
                page.locator(".calendar-options summary").click()
                page.select_option("[name=category]", "demo")
                page.locator(".calendar-filter button").click()
                page.locator(".periods a").nth(1).click()
                self.assertEqual(page.locator(".meeting").count(), 2)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                self.assertEqual(page.locator("[name=category]").input_value(), "demo")
                if folder := os.getenv("CALENDAR_SHOTS"):
                    page.screenshot(path=str(Path(folder)/f"agenda-{width}.png"), full_page=width >= 960)
                page.locator(".meeting").first.click(position={"x": 20, "y": 28})
                page.locator(".calendar-back").click()
                page.wait_for_url("**#schedule")
                self.assertEqual(page.locator(".periods [aria-current]").inner_text(), "Завтра")
                self.assertEqual(page.locator("[name=category]").input_value(), "demo")
            browser.close()
