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
        self.assertEqual(ids, [])
        self.assertContains(self.client.get("/events/"), "Конференция")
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

    @skipUnlessDBFeature("has_select_for_update")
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

    def test_virtual_dates_are_read_only_until_linked(self):
        from .services import reschedule
        from .resolver import upcoming_virtual
        from django.utils.html import escape
        self.save(interval_weeks=1)
        event = self.publish()
        first = upcoming_virtual(event_id=event.pk)[0]
        url = "/events/test/?" + first.link_query
        self.assertContains(self.client.get("/events/"), escape(first.link_query))
        self.assertContains(self.client.get(url), "Конференция")
        self.assertContains(self.client.get("/staff/events/?filter=future", secure=True), "Конференция")
        distant = timezone.localdate(first.effective_start_at) + timedelta(days=364)
        distant_page = self.client.get("/events/", {"day": distant, "span": 1})
        self.assertIn(event.pk, [meeting.event.pk for meeting in distant_page.context["page_obj"]])
        self.assertFalse(event.occurrences.exists())
        choice = f"{event.pk}:{first.slot_key}:{first.nominal_local_date}"
        form = {"generation": 0, "token": str(uuid4()), "occurrence": choice,
                "action": "save", "show_from": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
                "position": 0}
        self.assertEqual(self.client.post("/staff/notices/new/", form, secure=True).status_code, 302)
        concrete = event.occurrences.get()
        self.assertEqual(concrete.slot_key, first.slot_key)
        moved = reschedule(occurrence_id=concrete.public_id, expected_revision=1,
            starts_at=first.effective_start_at+timedelta(days=1), ends_at=first.effective_end_at+timedelta(days=1))
        self.assertContains(self.client.get(url), "Время мероприятия изменилось")
        self.assertEqual(self.client.get(url).context["occurrence"].pk, moved.pk)
        original_day = self.client.get("/events/", {"day": first.nominal_local_date, "span": 1})
        self.assertNotIn(event.pk, [meeting.event.pk for meeting in original_day.context["page_obj"]])
        self.assertEqual(event.occurrences.count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_parallel_references(self):
        from .resolver import pin, upcoming_virtual
        self.save(interval_weeks=1)
        event = self.publish()
        first = upcoming_virtual(event_id=event.pk)[0]
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return pin(event.pk, first.slot_key, first.nominal_local_date).public_id
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(len(set(pool.map(run, range(2)))), 1)
        self.assertEqual(event.occurrences.count(), 1)

    def test_move_postpone_cancel(self):
        from .resolver import upcoming_virtual
        from .exceptions import review, apply
        self.save(interval_weeks=1)
        event = self.publish()
        first = upcoming_virtual(event_id=event.pk)[0]
        public = "/events/test/?" + first.link_query
        ref = first.cms_reference
        url = f"/staff/events/item/test/meeting/{ref}/"
        self.assertContains(self.client.get(url, secure=True), "Проверить последствия")
        later = timezone.localtime(first.effective_start_at) + timedelta(days=1)
        form = dict(action="move", start=later.strftime("%Y-%m-%dT%H:%M"),
                    end=(later + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"))
        result = self.client.post(url, form, secure=True)
        self.assertFalse(event.occurrences.exists())
        confirm = {"token": result.context["token"], "confirm": "on"}
        self.assertEqual(self.client.post(url, confirm, secure=True).status_code, 302)
        self.assertEqual(self.client.post(url, confirm, secure=True).status_code, 400)
        item = event.occurrences.get()
        self.assertEqual(item.slot_key, first.slot_key)
        self.assertContains(self.client.get(public), "Время мероприятия изменилось")
        event.refresh_from_db()
        token, _ = review(self.key, event, ref, "postpone")
        apply(self.key, token, event.pk)
        self.assertContains(self.client.get(public), "Новая дата уточняется")
        event.refresh_from_db()
        token, _ = review(self.key, event, ref, "cancel")
        apply(self.key, token, event.pk)
        self.assertContains(self.client.get(public), "Мероприятие отменено")
        self.assertEqual(event.occurrences.get().public_id, item.public_id)

    def test_impact_fence(self):
        from .exceptions import review, apply
        from apps.content.models import Announcement
        self.save()
        event = self.publish()
        item = event.occurrences.get()
        token, _ = review(self.key, event, item.cms_reference, "cancel")
        Announcement.objects.create(slug="linked", occurrence=item, event=event,
            kind="event", show_from=self.now, status="published")
        with self.assertRaises(ValidationError):
            apply(self.key, token, event.pk)
        token, count = review(self.key, event, item.cms_reference, "cancel")
        self.assertEqual(count, 1)
        self.staff.grants.filter(capability="event.cancel").update(revoked_at=timezone.now())
        with self.assertRaises(PermissionDenied):
            apply(self.key, token, event.pk)
        self.assertEqual(event.occurrences.get().schedule_state, "scheduled")

    @skipUnlessDBFeature("has_select_for_update")
    def test_cancel_race(self):
        from .exceptions import review, apply
        self.save()
        event = self.publish()
        token, _ = review(self.key, event, event.occurrences.get().cms_reference, "cancel")
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return apply(self.key, token, event.pk)
            except ValidationError:
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(EventAudit.objects.filter(action="cancel").count(), 1)

    def series_setup(self):
        from .resolver import upcoming_virtual, pin
        self.save(interval_weeks=1)
        event = self.publish()
        first = upcoming_virtual(event_id=event.pk)[0]
        day = first.nominal_local_date + timedelta(days=7)
        row = pin(event.pk, first.slot_key, day)
        data = dict(start=str(day), stop=str(day), weeks=1, keep=False,
                    slots=[dict(key=str(first.slot_key), day=day.isoweekday(), clock="09:30", minutes=60)])
        return event, row, data

    def test_series_form(self):
        from .resolver import upcoming_virtual
        event, row, data = self.series_setup()
        url = "/staff/events/item/test/series/"
        self.assertContains(self.client.get(url, secure=True), "Проверить изменения")
        post = {"start":data["start"], "stop":data["stop"], "weeks":1,
                "form-TOTAL_FORMS":14, "form-INITIAL_FORMS":1,
                **{"form-0-"+k:v for k,v in data["slots"][0].items()}}
        response = self.client.post(url, post, secure=True)
        self.assertContains(response, "Новое время")
        confirm = dict(token=response.context["token"], confirm="on")
        self.assertEqual(self.client.post(url, confirm, secure=True).status_code, 302)
        self.assertEqual(self.client.post(url, confirm, secure=True).status_code, 400)
        row.refresh_from_db()
        self.assertEqual(timezone.localtime(row.effective_start_at).strftime("%H:%M"), "09:30")
        self.assertEqual(len(upcoming_virtual(event_id=event.pk)), 1)
        self.assertEqual(event.recurrence_rules.get(version=2).effective_to, row.nominal_local_date+timedelta(days=1))

    def test_series_keep_and_stale(self):
        from .series import review, apply
        event, row, data = self.series_setup()
        with self.assertRaises(ValidationError):
            review(self.key, event, dict(data, slots=data["slots"]*2))
        token, _, _ = review(self.key, event, dict(data, keep=True))
        before = row.effective_start_at
        with patch.object(EventAudit.objects, "create", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            apply(self.key, event, token)
        self.assertEqual(event.recurrence_rules.count(), 1)
        apply(self.key, event, token)
        row.refresh_from_db()
        self.assertTrue(row.preserved)
        self.assertEqual(row.effective_start_at, before)

    @skipUnlessDBFeature("has_select_for_update")
    def test_series_race(self):
        from .series import review, apply
        event, row, data = self.series_setup()
        token, _, _ = review(self.key, event, data)
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return apply(self.key, event, token)
            except ValidationError:
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(EventAudit.objects.filter(action="rule").count(), 1)

    def test_series_queries_and_new_binding(self):
        from .series import review, apply, inspect
        from .resolver import pin
        event, row, data = self.series_setup()
        token, _, _ = review(self.key, event, data)
        for weeks in range(1, 10):
            pin(event.pk, row.slot_key, row.nominal_local_date + timedelta(weeks=weeks))
        with self.assertNumQueries(5):
            _, changes, _ = inspect(event, data)
        self.assertEqual(len(changes), 10)
        with self.assertRaises(ValidationError):
            apply(self.key, event, token)
        fresh, _, _ = review(self.key, event, data)
        PermissionGrant.objects.filter(capability="event.cancel").delete()
        with self.assertRaises(PermissionDenied):
            apply(self.key, event, fresh)
        self.assertEqual(event.recurrence_rules.count(), 1)

    def test_creation_limited_to_weekly(self):
        from .cms import EventForm
        choices = EventForm().fields["interval_weeks"]
        self.assertIsNone(choices.clean(""))
        self.assertEqual(choices.clean("1"), 1)
        with self.assertRaises(ValidationError):
            choices.clean("2")
        with self.assertRaises(ValidationError):
            self.save(interval_weeks=2)
        self.assertFalse(Event.objects.filter(slug="test").exists())

    def test_cannot_inject_different_frequency(self):
        from .series import review
        event, row, data = self.series_setup()
        with self.assertRaises(ValidationError):
            review(self.key, event, dict(data, weeks=3))
        self.assertEqual(event.recurrence_rules.get().interval_weeks, 1)
