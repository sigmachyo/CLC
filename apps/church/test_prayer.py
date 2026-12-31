from datetime import timedelta

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Account, EmailIdentity, PermissionGrant, StaffAccess, StaffSession
from apps.accounts.staff import SESSION
from apps.accounts.tests import SANDBOX
from .models import PrayerRequest


@override_settings(**SANDBOX)
class PrayerVisibilityTests(TestCase):
    def test_consent_moderation_and_withdrawal(self):
        now = timezone.now()
        member = Account.objects.create(is_active=True)
        self.client.force_login(member, backend="apps.accounts.backends.SandboxEmailBackend")
        session = self.client.session
        session.update({"kclc_issued_at": int(now.timestamp()), "kclc_auth_version": member.auth_version})
        session.save()
        visitor = Client()
        moderator = Client()
        team = Account.objects.create(is_active=True)
        EmailIdentity.objects.create(account=team, email="team@example.invalid", verified_at=now)
        staff = StaffAccess.objects.create(account=team, status="active")
        key = StaffSession.objects.create(staff=staff, method="totp", auth_version=team.auth_version,
            access_version=staff.access_version, issued_at=now, mfa_verified_at=now, last_activity_at=now,
            expires_at=now+timedelta(hours=1))
        moderator.cookies[SESSION] = str(key.pk)
        self.assertEqual(moderator.get("/staff/prayer/", secure=True).status_code, 403)
        PermissionGrant.objects.create(staff=staff, capability="prayer.moderate", scope_type="global", valid_from=now)
        for body, options in [("Только команде", {}), ("Открытая просьба", {"public_consent": "on"})]:
            self.assertEqual(self.client.post("/prayer/", {"body": body, **options}, secure=True).status_code, 302)
            self.assertNotContains(visitor.get("/prayer/", secure=True), body)
            self.assertContains(moderator.get("/staff/prayer/", secure=True), body)
        private, public = PrayerRequest.objects.order_by("pk")
        def approve(item):
            return moderator.post("/staff/prayer/", {"request": item.pk, "action": "approve"}, secure=True)
        self.assertEqual(approve(private).status_code, 404)
        self.assertEqual(approve(public).status_code, 302)
        self.assertContains(visitor.get("/prayer/", secure=True), public.body)
        url = f"/prayer/{public.pk}/withdraw/"
        self.assertEqual(visitor.post(url, secure=True).status_code, 404)
        self.assertEqual(self.client.post(url, secure=True).status_code, 302)
        self.assertNotContains(visitor.get("/prayer/", secure=True), public.body)
