from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, Client
from django.utils import timezone

from apps.church.models import Location, Ministry
from apps.content.models import Announcement
from apps.events.services import create_one_off


class SearchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = timezone.now()
        self.card = Ministry.objects.create(title="Молодёжь", summary="Общение", participation="info",
                                           status="published", verified_at=self.now)
        self.row = create_one_off(slug="test",title="Молодежная встреча",status="published",
                                 starts_at=self.now+timedelta(days=1),ends_at=self.now+timedelta(days=2))
        self.notice = Announcement.objects.create(slug="info",title="Молодёжь и гости",kind="information",
            show_from=self.now-timedelta(days=1),show_until=self.now+timedelta(days=1),status="published")

    def search(self, text, **kwargs):
        return self.client.post("/search/",dict(q=text,**kwargs))

    def test_ranking_and_removal(self):
        page = self.search(" МОЛОДЕЖЬ ")
        self.assertEqual(page.context["items"][0]["title"],self.card.title)
        self.assertContains(page,self.notice.title)
        self.assertContains(self.search("молодеж"),self.row.event.title)
        self.card.status="hidden"
        self.card.save()
        self.notice.show_until=self.now
        self.notice.save()
        self.row.schedule_state="cancelled"
        self.row.save()
        self.assertEqual(self.search("молодеж").context["items"],[])

    def test_privacy_and_limits(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post("/search/",{"q":"test"}).status_code,403)
        self.assertNotContains(self.client.get("/search/?q=synthetic"),"synthetic")
        response = self.search("<script>synthetic")
        self.assertEqual(response["Referrer-Policy"],"same-origin")
        self.assertIn("noindex",response["X-Robots-Tag"])
        self.assertEqual(response["Cache-Control"],"no-store")
        self.assertNotContains(response,"<script>")
        for text in ("а","  ","а"*101,"аб "*9):
            self.assertEqual(self.search(text).status_code,400)
        self.assertEqual(self.search("test",section="accounts").status_code,400)
        self.assertEqual(self.search("test",page=6).status_code,400)
        with patch("apps.core.search.SLOTS.acquire",return_value=False):
            self.assertEqual(self.search("test").status_code,503)
        with patch("apps.core.search.limited",return_value=True):
            self.assertEqual(self.search("test").status_code,429)

    def test_pagination_and_places(self):
        for i in range(22):
            Location.objects.create(name=f"Пример {i}",public_address="Тестовая",catalog_visible=True,
                                    approved=True,verified_at=self.now)
        Location.objects.create(name="Пример закрытый",catalog_visible=False,approved=True,verified_at=self.now)
        page = self.search("пример",section="info")
        self.assertEqual(len(page.context["items"]),15)
        self.assertContains(page,"Дальше")
        more = self.search("пример",section="info",page=2)
        self.assertEqual(len(more.context["items"]),7)
        for hit in more.context["items"]:
            self.assertContains(self.client.get(hit["url"]),hit["title"])

    def test_group_disappears_when_fallback_withdrawn(self):
        from apps.church.models import GroupTerm, HomeGroup, ContactPoint
        from uuid import uuid4
        contact = ContactPoint.objects.create(kind="email",label="Офис",value="office@example.invalid",
                                               approved=True,verified_at=self.now)
        district = GroupTerm.objects.create(kind="district",name="Тестовый район",created_by=uuid4())
        HomeGroup.objects.create(title="Пример группы",district=district,fallback=contact,
                                 verified_at=self.now,status="published")
        self.assertEqual(len(self.search("район",section="groups").context["items"]),1)
        self.assertEqual(self.search("office",section="groups").context["items"],[])
        contact.withdrawn_at = self.now
        contact.save()
        self.assertEqual(self.search("район",section="groups").context["items"],[])
