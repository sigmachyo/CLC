from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import close_old_connections
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.content import test_cms
from .models import Material, Source, LibraryAudit
from .services import change, identity


@override_settings(**SANDBOX)
class LibraryTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        self.pk = uuid4()
        self.url = f"/staff/library/{self.pk}/"
        self.public = f"/library/item/{self.pk}/"
        for cap in ("media.manage","media.publish"):
            PermissionGrant.objects.create(staff=self.staff,capability=cap,scope_type="global",
                                           valid_from=timezone.now())
        self.data = dict(title="Проверочная запись",kind="sermon",summary="Тестовое описание")
        self.source = dict(url="https://youtu.be/test0000000?utm_medium=test",priority=5,
            expires_at=(timezone.localtime()+timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"))

    def post(self,version,action,**data):
        response = self.client.post(self.url,dict(generation=version,action=action,confirm="on",**data),secure=True)
        self.assertEqual(response.status_code,302)

    def test_ssr_and_expiry(self):
        self.assertContains(self.client.get("/staff/library/",secure=True),"Добавить материал")
        self.post(0,"save",**self.data)
        self.assertContains(self.client.get(self.url,secure=True),"Добавить источник")
        self.post(1,"attach",**self.source)
        with self.assertRaises(ValidationError):
            change(self.key,self.pk,2,"publish",confirmed=True)
        source = Source.objects.get()
        self.post(2,"approve",source=source.pk)
        self.assertEqual(self.client.get(self.public).status_code,404)
        self.post(3,"publish")
        # One batched query resolves approved preview sources for the whole page.
        with self.assertNumQueries(4):
            self.assertContains(self.client.get("/library/?kind=sermon"),self.data["title"])
        page = self.client.get(self.public)
        self.assertContains(page,"https://www.youtube.com/watch?v=test0000000")
        self.assertNotContains(page,"utm_medium")
        self.assertNotContains(page,"iframe")
        self.assertContains(self.client.post("/search/",{"q":"Проверочная"}),self.data["title"])
        now = timezone.now()
        Source.objects.update(checked_at=now-timedelta(days=2),expires_at=now-timedelta(days=1))
        self.assertEqual(self.client.get(self.public).status_code,404)
        self.assertNotContains(self.client.post("/search/",{"q":"Проверочная"}),self.data["title"])

    def test_fallback_and_denial(self):
        self.post(0,"save",**self.data)
        self.post(1,"attach",**self.source)
        first = Source.objects.get()
        self.post(2,"approve",source=first.pk)
        self.post(3,"attach",**dict(self.source,url="https://rutube.ru/video/"+"a"*32+"/",priority=1))
        second = Source.objects.get(provider="rutube")
        self.post(4,"approve",source=second.pk)
        self.post(5,"publish")
        player = self.client.get(self.public).context["sources"][0]
        self.assertEqual(player["name"], "RUTUBE")
        self.assertTrue(player["embed"].startswith("https://rutube.ru/play/embed/"))
        self.post(6,"block",source=second.pk)
        self.assertEqual(self.client.get(self.public).context["sources"][0]["name"],"YouTube")
        PermissionGrant.objects.filter(capability="media.publish").delete()
        with self.assertRaises(PermissionDenied):
            change(self.key,self.pk,7,"revoke",confirmed=True)

    def test_normalization(self):
        self.assertEqual(identity(self.source["url"]),identity("https://www.youtube.com/watch?v=test0000000"))
        for bad in ("http://youtu.be/test0000000","https://youtu.be.example.invalid/test0000000",
                    "https://youtu.be@other.invalid/test0000000","https://youtu.be/../test0000000"):
            with self.assertRaises(ValidationError):
                identity(bad)

    @skipUnlessDBFeature("has_select_for_update")
    def test_source_race(self):
        ids = [self.pk,uuid4()]
        for pk in ids:
            change(self.key,pk,0,"save",self.data)
        barrier = Barrier(2)
        def run(pk):
            try:
                barrier.wait(timeout=5)
                return change(self.key,pk,1,"attach",self.source)
            except ValidationError:
                return None
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,ids)),1)
        self.assertEqual(LibraryAudit.objects.filter(action="attach").count(),1)
        self.assertEqual(Source.objects.count(),1)
