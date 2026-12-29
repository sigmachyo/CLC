"""Rehearse a desk operator replacing a lost TOTP factor. Never capture the codes."""
import os
import secrets
from datetime import timedelta
from unittest.mock import patch

import pyotp
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.accounts.models import (Account, EmailIdentity, PermissionGrant, SecurityEvent,
                                  StaffAccess, StaffSession, StaffRecoveryCode)
from apps.accounts.tests import SANDBOX
from apps.registration import test_tickets
from scripts.staff_browser import local_https


@override_settings(**SANDBOX, ENABLE_REGISTRATION_SANDBOX=True, ENABLE_FINANCE_SANDBOX=True)
class RecoveryDrill(TransactionTestCase):
    proof = test_tickets.TicketTests.proof

    def test_operator(self):
        test_tickets.TicketTests.setUp(self)
        address = "operator@example.invalid"
        password = secrets.token_urlsafe(32)
        operator = Account.objects.create(is_active=True)
        operator.set_password(password)
        operator.save()
        EmailIdentity.objects.create(account=operator, email=address, verified_at=timezone.now())
        staff = StaffAccess.objects.create(account=operator, factor_type="totp")
        grant = PermissionGrant.objects.create(staff=staff, scope_type="occurrence",
            occurrence=self.meeting, capability="checkin.scan", valid_from=self.now,
            valid_until=self.now+timedelta(hours=1))
        now = timezone.now()
        with local_https() as origin, sync_playwright() as pw, patch(
                "django.utils.timezone.now", side_effect=lambda: now):
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH", "/usr/bin/chromium"))
            tab = browser.new_page(ignore_https_errors=True, viewport={"width":320,"height":680})
            tab.set_default_timeout(5000)
            tab.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin+"/")
                      else route.abort())

            def credentials():
                tab.fill("[name=email]", address)
                tab.fill("[name=password]", password)

            def submit():
                tab.locator("main form button").first.click()

            def login():
                tab.goto(origin+"/staff/login/")
                credentials()
                submit()
                tab.get_by_text("Подтверждение входа", exact=True).wait_for()

            def enter(key):
                tab.fill("[name=code]", pyotp.TOTP(key).at(now))
                submit()

            def fits():
                self.assertTrue(tab.evaluate("document.documentElement.scrollWidth <= innerWidth"))

            login()
            old = tab.locator("main code").text_content()
            enter(old)
            tab.get_by_text("Создать или отозвать резервные коды").click()
            now += timedelta(seconds=30)
            tab.locator("[name=confirm]").check()
            enter(old)
            backup = tab.locator("main li code").all_text_contents()
            self.assertEqual(len(backup), 10)
            fits()
            now += timedelta(seconds=30)
            login()
            enter(old)
            tab.wait_for_url(origin+"/staff/")
            tab.goto(origin+"/staff/recover/")
            credentials()
            tab.fill("[name=backup]", backup[0])
            submit()
            fits()
            replacement = tab.locator("main code").text_content()
            enter(replacement)
            tab.get_by_text("Приложение подключено", exact=True).wait_for()
            tab.goto(origin+"/staff/")
            tab.wait_for_url(origin+"/staff/login/")
            now += timedelta(seconds=30)
            login()
            enter(replacement)
            tab.get_by_text("Стойка регистрации", exact=True).click()
            tab.locator("main a").first.click()
            tab.fill("[name=code]", self.token)
            tab.get_by_text("Проверить и отметить вход", exact=True).click()
            tab.get_by_text("Вход отмечен", exact=True).wait_for()
            fits()
            self.assertEqual(tab.goto(origin+"/staff/payments/").status, 403)
            browser.close()
        self.assertEqual(StaffSession.objects.filter(staff=staff, revoked_at=None).count(), 1)
        self.assertTrue(StaffSession.objects.filter(staff=staff, revoked_at__isnull=False).exists())
        self.assertFalse(StaffRecoveryCode.objects.filter(staff=staff, used_at=None, revoked_at=None).exists())
        self.assertEqual(PermissionGrant.objects.get(staff=staff).pk, grant.pk)
        self.assertEqual(SecurityEvent.objects.filter(subject=operator.public_id,
            action__in=["staff.recovery.started", "staff.recovery.completed"]).count(), 2)
