from unittest.mock import patch
from django.core.exceptions import ValidationError
from django.test import TransactionTestCase,override_settings
from apps.accounts.tests import SANDBOX
from . import test_cms
from .editorial import change,home_defaults
from .services import homepage_data
from .models import PageAudit,Announcement
from datetime import timedelta
from django.utils import timezone


@override_settings(**SANDBOX)
class HomeTests(TransactionTestCase):
    setUp=test_cms.EditorTests.setUp
    url="/staff/pages/home/"

    def test_composition(self):
        self.assertContains(self.client.get(self.url,secure=True),"Ближайшее богослужение")
        data=home_defaults()
        data["title"]="Новый заголовок"
        fields=dict(title=data["title"],body=data["body"],generation=0,action="save")
        fields.update({"blocks-TOTAL_FORMS":5,"blocks-INITIAL_FORMS":5})
        for i,row in enumerate(data["blocks"]):
            for key in ("heading","kind","text"):
                fields[f"blocks-{i}-{key}"]=row[key]
            fields[f"blocks-{i}-ORDER"]=5-i
        fields["blocks-2-hidden"]="on"
        self.assertEqual(self.client.post(self.url,fields,secure=True).status_code,302)
        self.assertNotContains(self.client.get("/"),data["title"])
        self.assertContains(self.client.get(self.url+"1/?size=phone",secure=True),data["title"])
        change(self.key,"home",1,"publish",version=1)
        with self.assertNumQueries(8):
            result=self.client.get("/")
        self.assertContains(result,data["title"])
        self.assertNotContains(result,"Ближайшие мероприятия")
        html=result.content.decode()
        self.assertLess(html.index("Ближайшее богослужение"),html.index('id="life-title"'))
        change(self.key,"home",2,"hide")
        self.assertContains(self.client.get("/"),"Ближайшие мероприятия")
        self.assertEqual(PageAudit.objects.count(),3)

    def test_reject_unsafe_structure(self):
        for kind in ("events","script","text","hero"):
            data=home_defaults()
            data["blocks"][0]["kind"]=kind
            with self.assertRaises(ValidationError):
                change(self.key,"home",0,"save",data=data)
        with self.assertRaises(ValidationError):
            change(self.key,"about",0,"save",data=home_defaults())

    def test_live_preserves_promoted_notices(self):
        now=timezone.now()
        for i in range(8):
            Announcement.objects.create(slug=f"n{i}",title=f"Notice {i}",kind="information",
                status="published",featured=True,position=i+1,show_from=now-timedelta(hours=1),
                show_until=now+timedelta(days=1))
        with patch("apps.library.live.snapshot",return_value={"title":"Live"}):
            pages=[homepage_data(now,offset=i) for i in (0,6)]
            self.assertIsNone(pages[0]["hero_announcement"])
            self.assertEqual([x.slug for page in pages for x in page["announcements"]],[f"n{i}" for i in range(8)])
        self.assertEqual(homepage_data(now)["hero_announcement"].slug,"n0")
