from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, close_old_connections
from django.test import TransactionTestCase, override_settings, Client
from django.utils import timezone
from apps.accounts.models import Account, EmailIdentity, StaffAccess, PermissionGrant, StaffSession
from apps.accounts.staff import SESSION
from apps.accounts.tests import SANDBOX
from .editorial import change, activate
from .models import Page, PageSchedule, PageAudit, PageRevision


@override_settings(**SANDBOX)
class EditorTests(TransactionTestCase):
    url = "/staff/pages/about/"

    def setUp(self):
        now = timezone.now()
        owner = Account.objects.create(is_active=True)
        EmailIdentity.objects.create(account=owner, email="editor@example.invalid", verified_at=now)
        self.staff = StaffAccess.objects.create(account=owner, status="active")
        self.key = StaffSession.objects.create(staff=self.staff, auth_version=0, access_version=0,
            method="totp", issued_at=now, mfa_verified_at=now, last_activity_at=now,
            expires_at=now + timedelta(hours=8)).pk
        self.client.cookies[SESSION] = str(self.key)
        for capability in ("content.edit", "content.publish"):
            PermissionGrant.objects.create(staff=self.staff, capability=capability, scope_type="global",
                                           valid_from=now)
        self.data = {"title": "Знакомство", "body": "Вводный текст", "blocks": []}

    def save(self, generation=0, title="Знакомство"):
        return change(self.key, "about", generation, "save", data=dict(self.data, title=title))

    def test_ssr_and_escaping(self):
        self.assertEqual(self.client.get(self.url, secure=True).status_code, 200)
        self.assertFalse(Page.objects.exists())
        form = {"generation": 0, "title": "О нас", "body": "Текст", "action": "save",
                "blocks-TOTAL_FORMS": 2, "blocks-INITIAL_FORMS": 0,
                "blocks-0-kind": "faq", "blocks-0-heading": "Вопрос", "blocks-0-text": "<script>1</script>",
                "blocks-1-kind": "text", "blocks-1-heading": "Скрытый", "blocks-1-text": "Секрет",
                "blocks-1-hidden": "on"}
        self.assertEqual(self.client.post(self.url, form, secure=True).status_code, 302)
        self.assertNotContains(self.client.get("/about/"), "Вопрос")
        self.assertEqual(Client().get(self.url + "1/", secure=True).status_code, 403)
        preview = self.client.get(self.url + "1/?size=phone", secure=True)
        self.assertContains(preview, "&lt;script&gt;")
        self.assertNotContains(preview, "Секрет")
        self.assertEqual(preview["Cache-Control"], "no-store")
        self.assertEqual(self.client.post(self.url, {"generation": 1, "version": 1,
            "action": "publish", "confirm": "on"}, secure=True).status_code, 302)
        with self.assertNumQueries(4):
            public = Client().get("/about/")
        self.assertContains(public, "Вопрос")
        self.assertNotContains(public, "Секрет")
        self.assertNotContains(public, "<script>")
        self.assertEqual(self.client.post(self.url, form, secure=True).status_code, 400)
        self.assertEqual(PageAudit.objects.count(), 2)

    def test_revision_and_restore(self):
        first = self.save()
        self.save(1)
        self.assertEqual(PageAudit.objects.count(), 1)
        change(self.key, "about", 1, "publish", version=1)
        self.save(2, "Изменение")
        change(self.key, "about", 3, "publish", version=2)
        restored = change(self.key, "about", 4, "restore", version=1)
        self.assertNotEqual(first.pk, restored.pk)
        self.assertEqual(restored.source_version, 1)
        self.assertContains(self.client.get("/about/"), "Изменение")
        change(self.key, "about", 5, "hide")
        self.assertNotContains(self.client.get("/about/"), "Изменение")
        self.assertEqual(PageRevision.objects.filter(published_at__isnull=False).count(), 2)

    def test_acl_and_audit_failure(self):
        self.save()
        with patch.object(PageAudit.objects, "create", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            change(self.key, "about", 1, "publish", version=1)
        self.assertTrue(PageRevision.objects.get().working)
        self.staff.grants.filter(capability="content.publish").update(revoked_at=timezone.now())
        with self.assertRaises(PermissionDenied):
            change(self.key, "about", 1, "publish", version=1)
        self.assertFalse(Page.objects.get().published_revision_id)
        with self.assertRaises(ValidationError):
            change(self.key, "visit", 0, "save", data=dict(self.data, blocks=[{
                "position": 1, "kind": "visit", "heading": "Ссылка", "text": "", "hidden": False}]))
        self.assertFalse(Page.objects.filter(code="visit").exists())

    def schedule(self):
        self.save()
        change(self.key, "about", 1, "publish", version=1)
        self.save(2, "Новый текст")
        due = timezone.now() + timedelta(minutes=5)
        change(self.key, "about", 3, "schedule", version=2, due=due)
        self.save(4, "Поздняя правка")
        return PageSchedule.objects.get()

    def test_schedule_separate_from_draft(self):
        schedule = self.schedule()
        self.assertFalse(activate(schedule.pk))
        self.assertContains(self.client.get("/about/"), "Знакомство")
        with patch("django.utils.timezone.now", return_value=schedule.due):
            self.assertTrue(activate(schedule.pk))
            self.assertFalse(activate(schedule.pk))
        self.assertContains(self.client.get("/about/"), "Новый текст")
        self.assertNotContains(self.client.get("/about/"), "Поздняя правка")

    def test_schedule_revoked(self):
        schedule = self.schedule()
        self.staff.grants.filter(capability="content.publish").update(revoked_at=timezone.now())
        with patch("django.utils.timezone.now", return_value=schedule.due):
            self.assertFalse(activate(schedule.pk))
        self.assertContains(self.client.get("/about/"), "Знакомство")
        self.assertTrue(PageAudit.objects.filter(action="blocked").exists())

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_parallel_saves(self):
        self.save()
        barrier = Barrier(2)

        def run(index):
            try:
                barrier.wait(timeout=5)
                return self.save(1, str(index))
            except ValidationError:
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(Page.objects.get().generation, 2)
        self.assertEqual(PageRevision.objects.count(), 1)

    def test_cancel_retains_scheduled_content_for_restore(self):
        schedule = self.schedule()
        change(self.key, "about", 5, "cancel")
        self.assertContains(self.client.get(self.url, secure=True), "Не опубликовано")
        self.assertEqual(PageRevision.objects.get(working=True).title, "Поздняя правка")
        restored = change(self.key, "about", 6, "restore", version=schedule.revision.version_number)
        self.assertEqual(restored.title, "Новый текст")
        self.assertContains(self.client.get("/about/"), "Знакомство")
        self.assertFalse(PageSchedule.objects.exists())

    def test_hide_cancels_pending(self):
        schedule = self.schedule()
        change(self.key, "about", 5, "hide")
        self.assertFalse(activate(schedule.pk))
        self.assertFalse(Page.objects.get().published_revision_id)
        self.assertNotContains(self.client.get("/about/"), "Новый текст")

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_schedule_race(self):
        schedule = self.schedule()
        PageSchedule.objects.filter(pk=schedule.pk).update(due=timezone.now())
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return activate(schedule.pk)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run, range(2))), 1)
        self.assertEqual(PageAudit.objects.filter(action="activate").count(), 1)
