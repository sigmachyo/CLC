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
from apps.events.services import create_one_off
from .directory import change
from .models import DirectoryEntry, DirectoryAudit


@override_settings(**SANDBOX)
class DirectoryTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        for capability in ('contact.edit', 'contact.manage', 'places.edit', 'places.manage'):
            PermissionGrant.objects.create(staff=self.staff,capability=capability,scope_type="global",
                                           valid_from=timezone.now())
        self.pk = uuid4()
        self.url = f"/staff/directory/contact/{self.pk}/"
        self.data = dict(kind="email", label="Офис", value="office@example.invalid", position=0)

    def test_ssr_and_revocation(self):
        self.assertEqual(Client().get(self.url, secure=True).status_code, 403)
        self.assertContains(self.client.get("/staff/directory/", secure=True), "Добавить контакт")
        post = dict(action="save", generation=0, **self.data)
        self.assertEqual(self.client.post(self.url, dict(post,value="invalid"), secure=True).status_code, 400)
        self.assertFalse(DirectoryEntry.objects.exists())
        self.assertEqual(self.client.post(self.url, post, secure=True).status_code, 302)
        self.assertNotContains(self.client.get("/visit/"), self.data["value"])
        self.assertContains(self.client.get(self.url, secure=True), self.data["value"])
        publish = dict(action="publish", generation=1, confirm="on")
        self.assertEqual(self.client.post(self.url, publish, secure=True).status_code, 302)
        for path in ("/", "/visit/", "/events/"):
            self.assertContains(self.client.get(path), "mailto:office@example.invalid")
        self.assertEqual(self.client.post(self.url, publish, secure=True).status_code, 400)
        change(self.key, self.pk, "contact", 2, "save", dict(self.data, value="next@example.invalid"))
        self.assertNotContains(self.client.get("/"), "next@example.invalid")
        row = change(self.key, self.pk, "contact", 3, "withdraw", confirmed=True)
        self.assertFalse(row.draft or row.contact.value)
        self.assertNotContains(self.client.get("/visit/"), self.data["value"])
        with self.assertRaises(ValidationError):
            change(self.key, self.pk, "contact", 4, "save", self.data)

    def test_location(self):
        change(self.key, self.pk, "location", 0, "save", dict(name="Зал", public_address="Тестовый адрес",
                                                            catalog_visible=True))
        self.assertNotContains(self.client.get("/locations/"), "Тестовый адрес")
        row = change(self.key, self.pk, "location", 1, "publish", confirmed=True)
        now = timezone.now()
        create_one_off(slug="test", title="Тест", status="published", default_location=row.location,
                       starts_at=now+timedelta(days=1), ends_at=now+timedelta(days=2))
        for path in ("/locations/", "/events/test/"):
            self.assertContains(self.client.get(path), "Тестовый адрес")
        change(self.key, self.pk, "location", 2, "hide", confirmed=True)
        for path in ("/locations/", "/events/test/"):
            self.assertNotContains(self.client.get(path), "Тестовый адрес")

    def test_atomic_and_revoked(self):
        with patch.object(DirectoryAudit.objects, "create", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            change(self.key, self.pk, "contact", 0, "save", self.data)
        self.assertFalse(DirectoryEntry.objects.exists())
        change(self.key, self.pk, "contact", 0, "save", self.data)
        PermissionGrant.objects.filter(capability="contact.manage").delete()
        with self.assertRaises(PermissionDenied):
            change(self.key, self.pk, "contact", 1, "publish", confirmed=True)

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_concurrent_publication(self):
        change(self.key, self.pk, "contact", 0, "save", self.data)
        barrier = Barrier(2)

        def publish(_):
            try:
                barrier.wait(timeout=5)
                return change(self.key, self.pk, "contact", 1, "publish", confirmed=True)
            except ValidationError:
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(publish, range(2))), 1)
        self.assertEqual(DirectoryAudit.objects.count(), 2)

    @override_settings(REGION_WEBSITE_HOSTS=("church.example.invalid",))
    def test_region_expiry_and_host_removal(self):
        data = dict(city="Тестоград", name="Пример", website="https://church.example.invalid/")
        for url in ("", "http://church.example.invalid/", data["website"]+"?token=test"):
            with self.assertRaises(ValidationError):
                change(self.key, self.pk, "region", 0, "save", dict(data, website=url))
        change(self.key, self.pk, "region", 0, "save", data)
        self.assertNotContains(self.client.get("/regional-churches/"), data["city"])
        item = change(self.key, self.pk, "region", 1, "publish", confirmed=True).region
        with self.assertNumQueries(3):
            self.assertContains(self.client.get("/regional-churches/"), data["website"])
        with self.settings(REGION_WEBSITE_HOSTS=()):
            self.assertNotContains(self.client.get("/regional-churches/"), data["city"])
        item.verified_at = timezone.now() - timedelta(days=91)
        item.save()
        self.assertContains(self.client.get("/staff/directory/?review=1", secure=True), data["city"])
        self.assertContains(self.client.get("/regional-churches/"), data["city"])
        item.verified_at -= timedelta(days=14)
        item.save()
        self.assertNotContains(self.client.get("/regional-churches/"), data["city"])
        self.assertContains(self.client.get("/staff/directory/", secure=True), "Скрыто до проверки")

    def test_local_review_does_not_remove_stable_address(self):
        data = dict(name="Зал", public_address="Тестовый адрес", catalog_visible=True)
        change(self.key, self.pk, "location", 0, "save", data)
        item = change(self.key, self.pk, "location", 1, "publish", confirmed=True).location
        item.verified_at = timezone.now()-timedelta(days=200)
        item.save()
        self.assertContains(self.client.get("/staff/directory/?review=1", secure=True), "Проверьте сведения")
        self.assertContains(self.client.get("/locations/"), data["public_address"])

    def test_scoped_editors_do_not_inherit_other_modules(self):
        entry=change(self.key,self.pk,"contact",0,"save",self.data)
        change(self.key,self.pk,"contact",1,"publish",confirmed=True)
        PermissionGrant.objects.filter(capability__startswith="contact.").delete()
        response=self.client.get("/staff/directory/",secure=True)
        self.assertNotContains(response,"Добавить контакт")
        self.assertNotContains(response,entry.contact.label)
        self.assertContains(response,"Добавить место")
        self.assertEqual(self.client.get(self.url,secure=True).status_code,403)
        with self.assertRaises(PermissionDenied):
            change(self.key,self.pk,"contact",2,"withdraw",confirmed=True)
        PermissionGrant.objects.filter(capability__startswith="places.").delete()
        for path in ("directory","groups","ministries","verses"):
            self.assertEqual(self.client.get(f"/staff/{path}/",secure=True).status_code,403)
        PermissionGrant.objects.create(staff=self.staff,capability="groups.edit",scope_type="global",
                                       valid_from=timezone.now())
        self.assertContains(self.client.get(f"/staff/groups/{uuid4()}/",secure=True),self.data["value"])
        self.assertEqual(self.client.get(self.url,secure=True).status_code,403)
