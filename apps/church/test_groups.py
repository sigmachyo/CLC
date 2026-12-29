from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, close_old_connections
from django.test import TransactionTestCase, override_settings, Client
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.content import test_cms
from . import groups
from .models import ContactPoint, HomeGroup, GroupAudit


@override_settings(**SANDBOX)
class GroupTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        for capability in ('groups.edit', 'groups.manage'):
            PermissionGrant.objects.create(staff=self.staff,capability=capability,scope_type="global",
                                           valid_from=timezone.now())
        self.pk = uuid4()
        self.url = f"/staff/groups/{self.pk}/"
        self.public = f"/groups/{self.pk}/"
        self.general, self.direct = [ContactPoint.objects.create(kind="email", label="Офис", approved=True,
            verified_at=timezone.now(), value=f"{i}@example.invalid", position=i) for i in (1,2)]
        area = groups.add_term(self.key,dict(kind="district",name="Тестовый район"))
        self.data = dict(title="Вечерняя группа", district=area.pk, availability="open", youth=True, weekday=4,
                         clock="19:00", fallback=self.general.pk, contact=self.direct.pk)

    def publish(self):
        groups.change(self.key,self.pk,0,"save",self.data)
        return groups.change(self.key,self.pk,1,"publish",confirmed=True)

    def test_ssr_and_pause(self):
        self.assertEqual(Client().get(self.url,secure=True).status_code,403)
        self.assertContains(self.client.get("/staff/groups/", secure=True),"Добавить группу")
        post = dict(self.data,action="save",generation=0)
        self.assertEqual(self.client.post(self.url,post,secure=True).status_code,302)
        self.assertContains(self.client.get(self.url,secure=True),"Сохранённый черновик")
        self.assertNotContains(self.client.get(self.public),self.data["title"],status_code=404)
        decision = dict(action="publish",generation=1,confirm="on")
        self.assertEqual(self.client.post(self.url,decision,secure=True).status_code,302)
        with self.assertNumQueries(5):
            page = self.client.get("/home-meet/",{"district":self.data["district"]})
        self.assertContains(page,"Четверг, 19:00")
        self.assertContains(page,"законный представитель")
        self.assertContains(self.client.get(self.public),self.direct.value)
        groups.change(self.key,self.pk,2,"pause",confirmed=True)
        groups.change(self.key,self.pk,3,"verify",confirmed=True)
        self.assertNotContains(self.client.get(self.public),self.data["title"],status_code=404)
        groups.change(self.key,self.pk,4,"resume",confirmed=True)
        self.assertContains(self.client.get(self.public),self.data["title"])

    def test_expiry_and_contact_loss(self):
        item = self.publish()
        item.verified_at -= timedelta(days=75)
        item.save()
        page = self.client.get(self.public)
        self.assertNotContains(page,"19:00")
        self.assertNotContains(page,self.direct.value)
        self.assertContains(page,self.general.value)
        self.assertContains(self.client.get("/staff/groups/?review=1",secure=True),item.title)
        groups.change(self.key,self.pk,2,"verify",confirmed=True)
        self.direct.withdrawn_at = timezone.now()
        self.direct.save()
        self.assertNotContains(self.client.get(self.public),self.direct.value)
        self.general.approved=False
        self.general.save()
        self.assertNotContains(self.client.get("/home-meet/"),item.title)
        self.assertEqual(self.client.get(self.public).status_code,404)

    def test_privacy_and_grants(self):
        for invalid in (dict(summary="ул. Тестовая"), dict(summary="a@example.invalid"),dict(clock="")):
            with self.assertRaises(ValidationError):
                groups.change(self.key,self.pk,0,"save",dict(self.data,**invalid))
        self.assertFalse(HomeGroup.objects.exists())
        self.publish()
        PermissionGrant.objects.filter(capability="groups.manage").delete()
        with self.assertRaises(PermissionDenied):
            groups.change(self.key,self.pk,2,"withdraw",confirmed=True)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_competing_changes(self):
        self.publish()
        barrier = Barrier(2)
        def run(action):
            try:
                barrier.wait(timeout=5)
                return groups.change(self.key,self.pk,2,action,confirmed=True)
            except ValidationError:
                return None
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,["withdraw","hide"])),1)
        self.assertEqual(GroupAudit.objects.count(),3)
        self.assertEqual(self.client.get(self.public).status_code,404)
