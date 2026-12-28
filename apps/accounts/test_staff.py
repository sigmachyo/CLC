from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

import pyotp
from django.db import connection, close_old_connections
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone

from . import mfa, staff
from .models import Account, EmailIdentity, PermissionGrant, StaffAccess, StaffSession, StaffFactor
from .tests import SANDBOX, PASS


@override_settings(**SANDBOX)
class StaffTests(TransactionTestCase):
    def setUp(self):
        self.address = "editor@example.invalid"
        self.owner = Account.objects.create(is_active=True)
        self.owner.set_password(PASS)
        self.owner.save()
        EmailIdentity.objects.create(account=self.owner, email=self.address, verified_at=timezone.now())
        self.staff = StaffAccess.objects.create(account=self.owner)
        self.grant = PermissionGrant.objects.create(staff=self.staff, capability="content.view",
                                                   scope_type="global", valid_from=timezone.now())
        self.data = {"email": self.address, "password": PASS}

    def enroll(self):
        result = self.client.post("/staff/login/", self.data, secure=True)
        self.assertIn("no-store", result["Cache-Control"])
        secret = result.context["secret"]
        self.assertFalse(StaffSession.objects.exists())
        self.assertFalse(StaffFactor.objects.exists())
        now = timezone.now()
        code = pyotp.TOTP(secret).at(now)
        with patch("apps.accounts.mfa.timezone.now", return_value=now):
            response = self.client.post("/staff/verify/", {"code": code}, secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(secret.encode(), bytes(StaffFactor.objects.get().ciphertext))
        return secret, now

    def test_isolation_and_revocation(self):
        self.assertEqual(self.client.get("/staff/login/").status_code, 404)
        self.client.post("/accounts/login/", self.data, secure=True)
        self.assertEqual(self.client.get("/staff/", secure=True).status_code, 302)
        self.enroll()
        cookie = self.client.cookies[staff.SESSION]
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        with self.assertNumQueries(5):
            self.assertContains(self.client.get("/staff/", secure=True), "content.view")
        self.grant.revoked_at = timezone.now()
        self.grant.save()
        self.assertEqual(self.client.get("/staff/", secure=True).status_code, 302)
        self.client.post("/staff/logout/", secure=True)
        self.assertIsNotNone(StaffSession.objects.get().revoked_at)

    def test_replay_then_next_step(self):
        secret, now = self.enroll()
        token, setup = mfa.begin(self.address, PASS, "local")
        self.assertFalse(setup)
        otp = pyotp.TOTP(secret)
        with patch("apps.accounts.mfa.timezone.now", return_value=now):
            self.assertIsNone(mfa.confirm(token, otp.at(now)))
        later = now + timezone.timedelta(seconds=30)
        with patch("apps.accounts.mfa.timezone.now", return_value=later):
            self.assertTrue(mfa.confirm(token, otp.at(later)))
            self.assertIsNone(mfa.confirm(token, otp.at(later)))

    def test_expiry_and_limit(self):
        token, secret = mfa.begin(self.address, PASS, "local")
        for _ in range(5):
            self.assertIsNone(mfa.confirm(token, "bad"))
        self.assertIsNone(mfa.confirm(token, pyotp.TOTP(secret).now()))
        token, secret = mfa.begin(self.address, PASS, "local")
        later = timezone.now() + timezone.timedelta(minutes=6)
        with patch("apps.accounts.mfa.timezone.now", return_value=later):
            self.assertIsNone(mfa.confirm(token, pyotp.TOTP(secret).at(later)))
        self.assertFalse(StaffFactor.objects.exists())

    def test_csrf_and_no_grant(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post(
            "/staff/login/", self.data, secure=True).status_code, 403)
        self.grant.delete()
        self.assertIsNone(mfa.begin(self.address, PASS, "local"))

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_parallel_setup(self):
        pairs = [mfa.begin(self.address, PASS, "local") for _ in range(2)]
        barrier = Barrier(2)
        now = timezone.now()

        def run(pair):
            try:
                barrier.wait(timeout=5)
                return mfa.confirm(pair[0], pyotp.TOTP(pair[1]).at(now))
            finally:
                close_old_connections()

        with patch("apps.accounts.mfa.timezone.now", return_value=now), ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, pairs)), 1)
        self.assertEqual(StaffSession.objects.count(), 1)
        self.assertEqual(StaffFactor.objects.count(), 1)

    def test_device_controls(self):
        from .models import SecurityEvent
        secret, now = self.enroll()
        first = StaffSession.objects.get()
        later = now + timezone.timedelta(seconds=30)
        otp = pyotp.TOTP(secret)
        token, _ = mfa.begin(self.address, PASS, "local")
        with patch("apps.accounts.mfa.timezone.now", return_value=later):
            other = mfa.confirm(token, otp.at(later))
        later += timezone.timedelta(seconds=30)
        with patch("apps.accounts.mfa.timezone.now", return_value=later):
            page = self.client.get("/staff/sessions/", secure=True)
            self.assertNotContains(page, str(first.pk))
            self.assertNotContains(page, str(other))
            review = "/staff/sessions/review/"
            confirm = "/staff/sessions/confirm/"
            self.assertEqual(self.client.post(review, {"device": str(other)}, secure=True).status_code, 404)
            target = page.context["rows"][0]["selector"]
            operation = self.client.post(review, {"device": target}, secure=True).context["operation"]
            data = {"operation": operation, "code": otp.at(later)}
            self.assertEqual(self.client.post(confirm, data, secure=True).status_code, 302)
            self.assertEqual(StaffSession.objects.filter(revoked_at=None).count(), 1)
            self.assertIsNotNone(StaffSession.objects.get(pk=other).revoked_at)
            self.assertEqual(StaffSession.objects.get(revoked_at=None).expires_at, first.expires_at)
            self.assertEqual(self.client.post(confirm, data, secure=True).status_code, 403)
            data["operation"] = self.client.post(review, {"device": "all"}, secure=True).context["operation"]
            self.assertEqual(self.client.post(confirm, data, secure=True).status_code, 403)
        later += timezone.timedelta(seconds=30)
        with patch("apps.accounts.mfa.timezone.now", return_value=later):
            data["operation"] = self.client.post(review, {"device": "all"}, secure=True).context["operation"]
            data["code"] = otp.at(later)
            self.assertEqual(self.client.post(confirm, data, secure=True).status_code, 302)
            self.assertFalse(StaffSession.objects.filter(revoked_at=None).exists())
            self.assertTrue(SecurityEvent.objects.filter(action="staff.session.all").exists())

    def test_totp_cannot_view_audit(self):
        self.enroll()
        PermissionGrant.objects.create(staff=self.staff, capability="audit.view",
                                       scope_type="global", valid_from=timezone.now())
        self.assertEqual(self.client.get("/staff/audit/", secure=True).status_code, 404)

    @skipUnless(connection.vendor == "postgresql", "worker maintenance")
    def test_expired_session_cleanup(self):
        from django.contrib.sessions.models import Session
        from apps.core.jobs import schedule_auth_cleanup, claim_job, execute_claim
        from .maintenance import cleanup_sessions
        from .models import SecurityEvent, StaffChallenge, SessionIntent

        self.enroll()
        mfa.begin(self.address, PASS, "local")
        self.client.post("/staff/sessions/review/", {"device": "all"}, secure=True)
        self.assertTrue(SessionIntent.objects.exists())
        self.assertTrue(StaffChallenge.objects.exists())
        now = timezone.now()
        for i in range(3):
            Session.objects.create(session_key=f"synthetic{i}", session_data="", expire_date=now)
        Session.objects.create(session_key="future", session_data="", expire_date=now + timezone.timedelta(days=2))
        self.assertEqual(cleanup_sessions(now, limit=1), 1)
        self.assertTrue(StaffSession.objects.exists())
        later = now + timezone.timedelta(hours=9)
        schedule_auth_cleanup(later)
        self.assertTrue(execute_claim(claim_job(later), later))
        self.assertFalse(StaffSession.objects.exists())
        self.assertFalse(SessionIntent.objects.exists())
        self.assertFalse(StaffChallenge.objects.exists())
        self.assertTrue(SecurityEvent.objects.filter(action="staff.login").exists())
        self.assertEqual(Session.objects.get().session_key, "future")
