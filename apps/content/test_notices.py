from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import close_old_connections
from django.test import TransactionTestCase, override_settings, Client, skipUnlessDBFeature
from django.utils import timezone
from apps.accounts.tests import SANDBOX
from apps.events.services import create_one_off, reschedule
from apps.church.models import Location
from . import test_cms
from .models import Announcement, AnnouncementAudit, AnnouncementRevision
from .notices import mutate, activate_notice
from .services import homepage_data


@override_settings(**SANDBOX)
class NoticeTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        self.now = timezone.now()
        self.data = dict(title="Приглашение", summary="Содержание <script>alert()</script>",
            show_from=self.now - timedelta(hours=1), show_until=self.now + timedelta(days=2),
            featured=True, position=1, destination="visit", occurrence_id=None)

    def save(self, data=None, generation=0):
        return mutate(self.key, "sample", generation, "save", data=data or self.data)

    def test_ssr(self):
        token = uuid4()
        form = dict(self.data, token=str(token), generation=0, action="save")
        form.pop("occurrence_id")
        for field in ("show_from", "show_until"):
            form[field] = timezone.localtime(form[field]).strftime("%Y-%m-%dT%H:%M")
        url = f"/staff/notices/item/{token.hex}/"
        self.assertEqual(self.client.post("/staff/notices/new/", form, secure=True).status_code, 302)
        self.assertEqual(self.client.post("/staff/notices/new/", form, secure=True).status_code, 400)
        self.assertEqual(Announcement.objects.count(), 1)
        self.assertContains(self.client.get("/staff/notices/", secure=True), "Приглашение")
        self.assertEqual(Client().get(url + "1/", secure=True).status_code, 403)
        self.assertContains(self.client.get(url + "1/", secure=True), "&lt;script&gt;")
        public = f"/announcements/{token.hex}/"
        self.assertEqual(self.client.get(public).status_code, 404)
        decision = dict(action="release", generation=1, number=1, confirm="on")
        self.assertEqual(self.client.post(url, decision, secure=True).status_code, 302)
        self.assertContains(self.client.get("/"), "Приглашение", count=1)
        self.assertContains(self.client.get(public), 'href="/visit/"')
        self.assertEqual(self.client.post(url, decision, secure=True).status_code, 400)
        self.assertEqual(AnnouncementAudit.objects.count(), 2)

    def test_meeting_projection(self):
        venue = Location.objects.create(name="Зал А", approved=True, verified_at=self.now)
        meeting = create_one_off(slug="sample", title="Открытая встреча", status="published",
            default_location=venue, starts_at=self.now+timedelta(days=1), ends_at=self.now+timedelta(days=2))
        data = dict(self.data, occurrence_id=meeting.pk, title="", summary="", destination="", show_until=None)
        self.save(data)
        mutate(self.key, "sample", 1, "release", number=1)
        with self.assertNumQueries(10):  # Includes stored and recurring calendar markers.
            page = self.client.get("/")
        self.assertContains(page, "Зал А")
        self.assertRedirects(self.client.get("/announcements/sample/"),
                             f"/events/sample/?occurrence={meeting.public_id}", fetch_redirect_response=False)
        meeting.event.title = "Перенесённая встреча"
        meeting.event.save()
        venue.withdrawn_at = self.now
        venue.save()
        moved = reschedule(occurrence_id=meeting.public_id, expected_revision=1,
            starts_at=self.now+timedelta(days=3), ends_at=self.now+timedelta(days=4))
        with patch("django.utils.timezone.now", return_value=self.now+timedelta(days=3)):
            page = self.client.get("/")
            self.assertContains(page, "Перенесённая встреча")
            self.assertNotContains(page, "Зал А")
        moved.schedule_state = "cancelled"
        moved.save()
        self.assertNotContains(self.client.get("/"), "Перенесённая встреча")
        self.assertEqual(self.client.get("/announcements/sample/").status_code, 404)

    def scheduled(self):
        self.save()
        mutate(self.key, "sample", 1, "release", number=1)
        self.save(dict(self.data, title="Замена", show_from=self.now + timedelta(hours=1)), 2)
        mutate(self.key, "sample", 3, "release", number=2)
        self.save(dict(self.data, title="Новый черновик"), 4)
        return AnnouncementRevision.objects.get(phase="scheduled")

    def test_schedule_and_restore(self):
        scheduled = self.scheduled()
        self.assertFalse(activate_notice(scheduled.pk))
        self.assertContains(self.client.get("/"), "Приглашение")
        with patch("django.utils.timezone.now", return_value=scheduled.show_from):
            self.assertTrue(activate_notice(scheduled.pk))
            self.assertFalse(activate_notice(scheduled.pk))
            self.assertContains(self.client.get("/"), "Замена")
        mutate(self.key, "sample", 6, "restore", number=1)
        self.assertEqual(AnnouncementRevision.objects.get(phase="draft").title, "Приглашение")
        with patch("django.utils.timezone.now", return_value=scheduled.show_until):
            self.assertFalse(homepage_data()["hero_announcement"])

    def test_revocation_and_rollback(self):
        rev = self.scheduled()
        self.staff.grants.filter(capability="content.publish").update(revoked_at=self.now)
        with patch("django.utils.timezone.now", return_value=rev.show_from):
            self.assertFalse(activate_notice(rev.pk))
        self.assertTrue(AnnouncementAudit.objects.filter(action="blocked").exists())
        with self.assertRaises(PermissionDenied):
            mutate(self.key, "sample", 6, "hide")
        with patch.object(AnnouncementAudit.objects, "create", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.save(dict(self.data, title="Откат"), 6)
        self.assertFalse(AnnouncementRevision.objects.filter(title="Откат").exists())

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_publication(self):
        self.save()
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return mutate(self.key, "sample", 1, "release", number=1)
            except ValidationError:
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(AnnouncementAudit.objects.filter(action="publish").count(), 1)

    def test_priority_and_paging(self):
        for i in range(9):
            slug = f"notice-{i}"
            mutate(self.key, slug, 0, "save", data=dict(self.data, title=f"Карточка {i}", position=8-i))
            mutate(self.key, slug, 1, "release", number=1)
        first = self.client.get("/")
        self.assertContains(first, "Карточка 8", count=1)
        self.assertContains(first, "Ещё объявления")
        self.assertNotContains(first, "Карточка 0")
        second = self.client.get("/?notices=6")
        self.assertContains(second, "Карточка 0")
        self.assertNotContains(second, "Карточка 7")
        mutate(self.key, "notice-8", 2, "hide")
        self.assertEqual(homepage_data()["hero_announcement"].title, "Карточка 7")

    def test_search_and_early_end(self):
        meeting = create_one_off(slug="test", title="Целевая встреча", status="published",
            starts_at=self.now+timedelta(days=1), ends_at=self.now+timedelta(days=2))
        create_one_off(slug="other", title="Другое событие", status="published",
            starts_at=self.now+timedelta(days=1), ends_at=self.now+timedelta(days=2))
        result = self.client.get("/staff/notices/new/", {"meeting": "Целевая"}, secure=True)
        self.assertContains(result, "Целевая встреча")
        self.assertNotContains(result, "Другое событие")
        data = dict(self.data, occurrence_id=meeting.pk, title="", summary="", destination="",
                    show_until=self.now+timedelta(hours=1))
        self.save(data)
        mutate(self.key, "sample", 1, "release", number=1)
        self.assertIsNotNone(homepage_data()["hero_announcement"])
        self.assertIsNone(homepage_data(data["show_until"])["hero_announcement"])
