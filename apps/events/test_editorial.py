from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, close_old_connections
from django.test import TransactionTestCase, override_settings, Client
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.content import test_cms
from .editorial import mutate, activate
from .models import Event, EventRevision, EventAudit, EventOccurrence


@override_settings(**SANDBOX)
class EventEditorTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        self.now = timezone.now()
        for cap in ("event.manage", "event.publish", "event.cancel"):
            PermissionGrant.objects.create(staff=self.staff, capability=cap, scope_type="global",
                                           valid_from=self.now)
        self.data = dict(title="Конференция", summary="Кратко", description="Описание", category_id=None,
                         default_location_id=None, online_description="Онлайн", registration_mode="none",
                         show_in_calendar=True, show_on_home=True, is_main_service=False,
                         starts_at=self.now + timedelta(days=2), ends_at=self.now + timedelta(days=3),
                         interval_weeks=None)

    def save(self, **kwargs):
        return mutate(self.key, "test", 0, "save", data=dict(self.data, **kwargs), create=True)

    def publish(self, due=None):
        return mutate(self.key, "test", 1, "publish", number=1, due=due)

    def test_ssr_and_rollback(self):
        token = uuid4()
        self.assertEqual(self.client.get("/staff/events/new/", secure=True).status_code, 200)
        self.assertFalse(Event.objects.exists())
        form = dict(self.data, action="save", generation=0, token=str(token))
        form = {k:v for k,v in form.items() if v or k == "generation"}
        for name in ("starts_at", "ends_at"):
            form[name] = timezone.localtime(form[name]).strftime("%Y-%m-%dT%H:%M")
        self.assertEqual(self.client.post("/staff/events/new/", form, secure=True).status_code, 302)
        url = f"/staff/events/item/{token.hex}/"
        self.assertEqual(Client().get(url+"1/", secure=True).status_code, 403)
        self.assertContains(self.client.get(url+"1/", secure=True), "Конференция")
        self.assertEqual(self.client.get(f"/events/{token.hex}/").status_code, 404)
        decision = {"generation": 1, "action": "publish", "confirm": "on", "number": 1}
        with patch.object(EventAudit.objects, "create", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.client.post(url, decision, secure=True)
        self.assertFalse(EventOccurrence.objects.exists())
        self.assertEqual(self.client.post(url, decision, secure=True).status_code, 302)
        self.assertEqual(self.client.post(url, decision, secure=True).status_code, 400)
        self.assertContains(self.client.get("/events/"), "Конференция")
        self.assertContains(self.client.get("/staff/events/", secure=True), "Конференция")

    def test_draft_validation_and_scope(self):
        event = self.save(description="", starts_at=None, ends_at=None)
        with self.assertRaises(ValidationError):
            self.publish()
        other = Event.objects.create(slug="elsewhere", title="Чужой")
        self.staff.grants.filter(capability__startswith="event.").update(scope_type="event", event=other)
        self.assertNotContains(self.client.get("/staff/events/", secure=True), "Конференция")
        self.assertEqual(self.client.get("/staff/events/item/test/", secure=True).status_code, 404)
        with self.assertRaises(PermissionDenied):
            mutate(self.key, event.slug, 1, "save", data=self.data)

    def test_weekly_and_content_only_restore(self):
        self.save(interval_weeks=1)
        event = self.publish()
        ids = list(event.occurrences.order_by("pk").values_list("public_id", flat=True))
        self.assertGreater(len(ids), 10)
        data = dict(self.data, starts_at=None, ends_at=None, title="Замена")
        mutate(self.key, "test", 2, "save", data=data)
        self.assertContains(self.client.get("/events/test/"), "Конференция")
        mutate(self.key, "test", 3, "publish", number=2)
        mutate(self.key, "test", 4, "restore", number=1)
        self.assertContains(self.client.get("/events/test/"), "Замена")
        self.assertFalse(EventRevision.objects.get(phase="draft").starts_at)
        self.assertEqual(ids, list(event.occurrences.order_by("pk").values_list("public_id", flat=True)))

    def test_scheduled_permission_loss(self):
        self.save()
        due = self.now + timedelta(hours=2)
        self.publish(due)
        rev = EventRevision.objects.get()
        self.staff.grants.filter(capability="event.publish").update(revoked_at=self.now)
        with patch("django.utils.timezone.now", return_value=due):
            self.assertFalse(activate(rev.pk))
        self.assertTrue(EventAudit.objects.filter(action="blocked").exists())
        self.assertFalse(EventOccurrence.objects.exists())

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_racing_publications(self):
        self.save()
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return self.publish()
            except ValidationError:
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(EventOccurrence.objects.count(), 1)
        self.assertEqual(EventAudit.objects.filter(action="publish").count(), 1)
