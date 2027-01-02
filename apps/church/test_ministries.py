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
from apps.events.services import create_one_off
from . import ministries
from .models import ContactPoint, Ministry, MinistryAudit


@override_settings(**SANDBOX)
class MinistryTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        for capability in ('ministry.edit', 'ministry.manage'):
            PermissionGrant.objects.create(staff=self.staff,capability=capability,scope_type="global",
                                           valid_from=timezone.now())
        self.pk = uuid4()
        self.url = f"/staff/ministries/{self.pk}/"
        self.public = f"/ministries/{self.pk}/"
        self.point = ContactPoint.objects.create(kind="email", label="Офис", approved=True,
            verified_at=timezone.now(), value="office@example.invalid")
        direction = ministries.add_direction(self.key,dict(title="Поддержка"))
        self.data = dict(title="Встреча гостей", direction=direction.pk, participation="team",
                         summary="Помогаем гостям", contact=self.point.pk, instructions="Напишите команде")

    def publish(self):
        ministries.change(self.key,self.pk,0,"save",self.data)
        return ministries.change(self.key,self.pk,1,"publish",confirmed=True)

    def test_edit_existing_import_at_generation_zero(self):
        item = Ministry.objects.create(
            pk=self.pk, title="Публичное служение", summary="Краткое описание",
            status="published", participation="info", verified_at=timezone.now(),
        )
        ministries.change(self.key, self.pk, 0, "save", self.data)
        item.refresh_from_db()
        self.assertEqual(item.generation, 1)
        self.assertEqual(item.title, "Публичное служение")
        self.assertEqual(item.draft["title"], self.data["title"])

    def test_ssr_and_pause(self):
        self.assertContains(self.client.get("/staff/ministries/",secure=True),"Добавить служение")
        post = dict(self.data,action="save",generation=0)
        self.assertEqual(self.client.post(self.url,post,secure=True).status_code,302)
        self.assertContains(self.client.get(self.url,secure=True),"Сохранённый черновик")
        self.assertEqual(self.client.get(self.public).status_code,404)
        decision = dict(action="publish",generation=1,confirm="on")
        self.assertEqual(self.client.post(self.url,decision,secure=True).status_code,302)
        self.assertContains(self.client.get(self.url,secure=True),self.public)
        with self.assertNumQueries(4):
            page = self.client.get("/ministries/",{"direction":self.data["direction"],"q":"гостей"})
        self.assertContains(page,self.data["title"])
        self.assertContains(self.client.get(self.public),"Хочу помочь")
        ministries.change(self.key,self.pk,2,"pause",confirmed=True)
        ministries.change(self.key,self.pk,3,"verify",confirmed=True)
        self.assertNotContains(self.client.get(self.public),"Хочу помочь")
        ministries.change(self.key,self.pk,4,"resume",confirmed=True)
        self.assertContains(self.client.get(self.public),"Хочу помочь")

    def test_event_and_expiry(self):
        now = timezone.now()
        row = create_one_off(slug="test",title="Тестовая встреча",status="published",
                                   starts_at=now+timedelta(days=1),ends_at=now+timedelta(days=2))
        self.data["event"] = row.event_id
        with self.assertRaises(ValidationError):
            ministries.change(self.key,self.pk,0,"save",dict(self.data,note="Регулярно"))
        item = self.publish()
        item.verified_at -= timedelta(days=105)
        item.save()
        page = self.client.get(self.public)
        self.assertNotContains(page,"Хочу помочь")
        self.assertContains(page,"Тестовая встреча")
        row.schedule_state="cancelled"
        row.save()
        self.assertNotContains(self.client.get(self.public),"Тестовая встреча")
        self.assertContains(self.client.get("/staff/ministries/?review=1",secure=True),item.title)

    def test_contact_and_grants(self):
        self.publish()
        self.point.approved=False
        self.point.save()
        self.assertNotContains(self.client.get(self.public),"Хочу помочь")
        with self.assertRaises(ValidationError):
            ministries.change(self.key,self.pk,2,"verify",confirmed=True)
        PermissionGrant.objects.filter(capability="ministry.manage").delete()
        with self.assertRaises(PermissionDenied):
            ministries.change(self.key,self.pk,2,"withdraw",confirmed=True)

    @skipUnlessDBFeature("has_select_for_update")
    def test_competing_changes(self):
        self.publish()
        barrier = Barrier(2)
        def run(action):
            try:
                barrier.wait(timeout=5)
                return ministries.change(self.key,self.pk,2,action,confirmed=True)
            except ValidationError:
                return None
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,["withdraw","hide"])),1)
        self.assertEqual(MinistryAudit.objects.count(),3)
        self.assertEqual(self.client.get(self.public).status_code,404)
