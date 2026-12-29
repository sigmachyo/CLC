from datetime import timedelta
from django.test import TestCase
from django.utils import timezone
from django.db import IntegrityError, transaction
from django.core.exceptions import ValidationError
from apps.church.models import Location
from apps.events.services import create_one_off,reschedule
from apps.events.models import Event,EventOccurrence
from .models import Announcement,Page,PageRevision
from .services import homepage_data

class PublicBoundaryTests(TestCase):
    def setUp(self):
        self.now=timezone.now()
        self.start=self.now+timedelta(days=2)
        self.end=self.start+timedelta(hours=1)
    def event(self,slug="event",**kwargs):
        return create_one_off(slug=slug,title="Тест "+slug,starts_at=self.start,ends_at=self.end,**kwargs)
    def announcement(self,slug="notice",**kwargs):
        data=dict(slug=slug,kind="information",title="Test notice",status="published",
                  show_from=self.now-timedelta(hours=1),show_until=self.now+timedelta(hours=1))
        data.update(kwargs)
        return Announcement.objects.create(**data)
    def test_empty_site_and_security(self):
        for url in ["/","/about/","/visit/","/alpha/","/events/","/healthz/"]:
            r=self.client.get(url)
            self.assertEqual(r.status_code,200,url)
            self.assertEqual(r["Cache-Control"],"no-store")
            self.assertIn("frame-ancestors 'none'",r["Content-Security-Policy"])
    def test_disabled_modules_not_mounted(self):
        for url in ["/news/","/prayer/","/library/kids/","/api/push/test/","/api/debug/stream-status/","/admin/","/accounts/signup/","/accounts/login/","/manage/","/donate/success/","/media/anything"]:
            self.assertEqual(self.client.get(url).status_code,404,url)
    def test_visibility_independent_of_home_calendar(self):
        self.event("draft",show_on_home=True)
        hidden=self.event("not-in-calendar",status="published",show_in_calendar=False,show_on_home=True)
        self.assertEqual(self.client.get("/events/draft/").status_code,404)
        self.assertNotContains(self.client.get("/events/"),"Тест not-in-calendar")
        self.assertContains(self.client.get("/"),"Тест not-in-calendar")
        self.assertEqual(self.client.get("/events/not-in-calendar/").status_code,200)
    def test_announcement_priority_and_expiry(self):
        first=self.announcement("first",featured=True,position=1)
        self.announcement("second",featured=True,position=2)
        self.announcement("expired",featured=True,show_from=self.now-timedelta(hours=4),show_until=self.now-timedelta(hours=1))
        self.announcement("hidden",status="hidden",featured=True)
        data=homepage_data(self.now)
        self.assertEqual(data["hero_announcement"].pk,first.pk)
        self.assertEqual([x.slug for x in data["announcements"]],["second"])
        self.assertEqual(self.client.get("/announcements/expired/").status_code,404)
        self.assertEqual(self.client.get("/announcements/hidden/").status_code,404)
    def test_cancelled_event_not_promoted(self):
        meeting=self.event(status="published",show_on_home=True)
        self.announcement(kind="event",event=meeting.event,featured=True,title="")
        self.assertIsNotNone(homepage_data(self.now)["hero_announcement"])
        meeting.schedule_state="cancelled"
        meeting.save()
        self.assertIsNone(homepage_data(self.now)["hero_announcement"])
        self.assertContains(self.client.get("/events/event/"),"Мероприятие отменено")
    def test_withdrawn_location_immediately_hidden(self):
        location=Location.objects.create(name="Внутренняя запись",public_address="PRIVATE",approved=True,verified_at=self.now)
        self.event(status="published",default_location=location)
        self.assertContains(self.client.get("/events/event/"),"PRIVATE")
        location.withdrawn_at=self.now
        location.save()
        self.assertNotContains(self.client.get("/events/event/"),"PRIVATE")
    def test_reschedule_preserves_uuid_and_rejects_stale_revision(self):
        meeting=self.event(status="published")
        moved=reschedule(occurrence_id=meeting.public_id,expected_revision=1,starts_at=self.start+timedelta(days=1),ends_at=self.end+timedelta(days=1))
        self.assertEqual(meeting.public_id,moved.public_id)
        self.assertEqual(moved.revision,2)
        with self.assertRaises(ValidationError):
            reschedule(occurrence_id=meeting.public_id,expected_revision=1,starts_at=self.start,ends_at=self.end)
    def test_published_page_pointer_and_escaping(self):
        page=Page.objects.create(code="about")
        version=PageRevision.objects.create(page=page,version_number=1,title="Approved",body="<script>alert(1)</script>")
        self.assertNotContains(self.client.get("/about/"),"alert(1)")
        version.published_at = self.now
        version.save()
        page.published_revision = version
        page.save()
        self.assertContains(self.client.get("/about/"),"&lt;script&gt;")
        self.assertNotContains(self.client.get("/about/"),"<script>")
        PageRevision.objects.create(page=page,version_number=2,title="Draft",body="SECRET_DRAFT")
        self.assertNotContains(self.client.get("/about/"),"SECRET_DRAFT")
    def test_db_rejects_second_oneoff(self):
        meeting=self.event()
        with self.assertRaises(IntegrityError),transaction.atomic():
            EventOccurrence.objects.create(event=meeting.event,effective_start_at=self.start,effective_end_at=self.end)
    def test_legacy_redirect_drops_query_and_refuses_post(self):
        self.assertRedirects(self.client.get("/calendar/?email=private"),"/events/",fetch_redirect_response=False)
        self.assertEqual(self.client.post("/calendar/").status_code,405)


class PublicPathTests(TestCase):
    def test_exact_redirects(self):
        for old, new in (("/o-cerkvi-xristianskoj-zhizni/", "/about/"),
                         ("/ministries/alfa-kurs/", "/alpha/"),
                         ("/event-kalendar/", "/events/"), ("/calendar/", "/events/"),
                         ("/library/events/", "/events/"), ("/groups/", "/home-meet/"),
                         ("/map/", "/locations/"), ("/cerkvi-v-drugix-gorodax/", "/locations/#cities")):
            with self.subTest(path=old):
                response = self.client.get(old, {"next":"https://example.invalid/", "email":"test@example.invalid"})
                self.assertRedirects(response, new, fetch_redirect_response=False)
                self.assertEqual(self.client.post(old).status_code, 405)
                self.assertEqual(self.client.get(new.split("#")[0]).status_code, 200)
        self.assertContains(self.client.get("/locations/"), 'id="cities"')
        self.assertEqual(self.client.get("/ministries/never-mapped/").status_code, 404)
