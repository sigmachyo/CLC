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
        self.assertNotContains(self.client.get("/places/"), "Тестовый адрес")
        row = change(self.key, self.pk, "location", 1, "publish", confirmed=True)
        now = timezone.now()
        create_one_off(slug="test", title="Тест", status="published", default_location=row.location,
                       starts_at=now+timedelta(days=1), ends_at=now+timedelta(days=2))
        for path in ("/places/", "/events/test/"):
            self.assertContains(self.client.get(path), "Тестовый адрес")
        change(self.key, self.pk, "location", 2, "hide", confirmed=True)
        for path in ("/places/", "/events/test/"):
            self.assertNotContains(self.client.get(path), "Тестовый адрес")

    def test_atomic_and_revoked(self):
        with patch.object(DirectoryAudit.objects, "create", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            change(self.key, self.pk, "contact", 0, "save", self.data)
        self.assertFalse(DirectoryEntry.objects.exists())
        change(self.key, self.pk, "contact", 0, "save", self.data)
        PermissionGrant.objects.filter(capability="content.publish").delete()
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
