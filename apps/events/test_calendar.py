from datetime import datetime, timedelta
from unittest.mock import patch

from django.test import TestCase

from .calendar import calendar_context
from .models import EventCategory
from .recurrence import CHURCH_TZ, cancel_occurrence
from .services import create_one_off, next_service, reschedule


class CalendarTests(TestCase):
    def setUp(self):
        self.now = datetime(2030, 10, 4, 22, 30, tzinfo=CHURCH_TZ)
        self.midnight = self.now.replace(hour=0, minute=0)
        clock = patch("django.utils.timezone.now", return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def meeting(self, slug, start, end=None, **fields):
        return create_one_off(slug=slug, title=slug, status="published", starts_at=start,
                              ends_at=end or start + timedelta(hours=1), **fields)

    def test_calendar_boundaries(self):
        self.meeting("continues", self.now - timedelta(days=2), self.now + timedelta(hours=3))
        self.meeting("ended", self.now - timedelta(hours=2), self.now)
        stop = self.midnight + timedelta(days=30)
        self.meeting("just-inside", stop - timedelta(minutes=1))
        self.meeting("outside", stop)
        with self.assertNumQueries(8):  # Includes the banner strip and stored/recurring month markers.
            result = self.client.get("/events/")
        self.assertEqual([x.event.slug for x in result.context["page_obj"]], ["continues", "just-inside"])
        self.assertContains(result, "5 октября 2030, 01:30")
        self.assertEqual(self.client.get("/events/outside/").status_code, 200)
        result = self.client.get("/events/", {"day": stop.date(), "span": 1})
        self.assertEqual([x.event.slug for x in result.context["page_obj"]], ["just-inside", "outside"])

    def test_category_privacy_and_jump(self):
        category = EventCategory.objects.create(code="open", label="Общая")
        hidden = EventCategory.objects.create(code="private", label="Скрытая категория")
        self.meeting("private", self.now, category=hidden, show_in_calendar=False)
        self.meeting("other", self.now)
        self.meeting("later", self.now + timedelta(days=40), category=category)
        result = self.client.get("/events/", {"category": category.code})
        self.assertNotContains(result, hidden.label)
        self.assertContains(result, "К ближайшему мероприятию")
        follow = self.client.get("/events/?" + result.context["jump"])
        self.assertContains(follow, "later")
        self.assertNotContains(follow, "other")
        self.assertEqual(self.client.get("/events/", {"category": "private"}).status_code, 400)
        for params in ({"day": "9999-12-31"}, {"day": "2020-01-01"}, {"span": "120"}):
            self.assertEqual(self.client.get("/events/", params).status_code, 400)

    def test_month_marks_only_public_overlapping_days(self):
        self.meeting("overnight", self.now, self.midnight + timedelta(days=2))
        self.meeting("hidden", self.now, show_in_calendar=False)
        grid = calendar_context({})["month"]
        cells = dict(grid["cells"])
        self.assertEqual(cells[self.now.date()], {"title": "overnight", "count": 1})
        self.assertEqual(cells[(self.now + timedelta(days=1)).date()]["count"], 1)
        self.assertIsNone(cells[(self.now + timedelta(days=2)).date()])
        self.assertNotIn("month", calendar_context({"view": "list"}))

    def test_service_and_reschedule(self):
        self.meeting("ongoing", self.now - timedelta(minutes=10), is_main_service=True)
        future = self.meeting("future", self.now + timedelta(hours=1), is_main_service=True,
                              online_description="Описание подключения")
        self.assertEqual(next_service(), future)
        moved = reschedule(occurrence_id=future.public_id, expected_revision=1,
                           starts_at=self.now+timedelta(days=2), ends_at=self.now+timedelta(days=3))
        self.assertContains(self.client.get("/events/"), "Перенесено")
        self.assertContains(self.client.get("/events/future/"), "Описание подключения")
        cancel_occurrence(occurrence_id=moved.public_id, expected_revision=2)
        self.assertIsNone(next_service())
        self.assertContains(self.client.get("/events/"), "Отменено")
        self.assertNotContains(self.client.get("/events/future/"), "Свободный вход")

    def test_order_and_pagination(self):
        for index in range(21):
            self.meeting(f"test-{index}", self.now)
        result = calendar_context({"span": "7", "page": "2"})
        self.assertEqual([x.event.slug for x in result["page_obj"]], ["test-20"])
        self.assertIn("span=7", result["current"])

    def test_calendar_round_trip(self):
        category = EventCategory.objects.create(code="open", label="Общая")
        for index in range(21):
            self.meeting(f"open-{index}", self.now, category=category)
        response = self.client.get("/events/", {"span": 7, "category": "open", "page": 2})
        context = response.context
        self.assertIn("category=open", context["periods"][1][1])
        self.assertEqual(context["periods"][1][0], "Завтра")
        item = context["page_obj"][0]
        detail = self.client.get(f"/events/{item.event.slug}/?{item.link_query}&{context['calendar_origin']}")
        self.assertContains(detail, "#schedule")
        result = self.client.get("/events/?" + detail.context["calendar_return"])
        self.assertEqual(result.context["page_obj"].number, 2)
        self.assertContains(result, "open-20")

    def test_untrusted_or_expired_calendar_origin(self):
        from .calendar import calendar_return
        params = dict(cal_day="2030-10-04", cal_span="7", cal_page="1")
        for change in (dict(cal_category="//outside.test"), dict(cal_page="-1"),
                       dict(cal_span="3000"), dict(cal_day="2030-10-03")):
            self.assertEqual(calendar_return(params | change), "")
