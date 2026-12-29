from pathlib import Path
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings, Client
from django.urls import reverse
from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.content.test_covers import fixture
from apps.content.models import EditorialImage
from apps.content.covers import Decision, Upload
from . import test_ministries, ministries, ministry_covers
from .models import MinistryAudit


@override_settings(**SANDBOX)
class CoverTests(TransactionTestCase):
    def setUp(self):
        test_ministries.MinistryTests.setUp(self)
        self.enterContext(override_settings(EDITORIAL_STORAGE=Path(self.enterContext(TemporaryDirectory()))))
        self.endpoint = self.url+"cover/"
        ministries.change(self.key,self.pk,0,"save",self.data)

    def upload(self, generation):
        return self.client.post(self.endpoint,dict(generation=generation,action="add",own="on",
            perpetual="on",alt="Мост",rights_ref="TEST",image=fixture()),secure=True)

    def test_publication_and_revocation(self):
        self.assertEqual(self.upload(1).status_code,302)
        image = EditorialImage.objects.get()
        guest = Client()
        url = reverse("ministry_image",args=[self.pk,image.public_id])
        preview = reverse("ministry_preview_image",args=[self.pk,image.public_id])
        self.assertContains(self.client.get(self.url,secure=True),preview)
        self.assertEqual(self.client.get(preview,secure=True).status_code,200)
        self.assertNotEqual(guest.get(preview,secure=True).status_code,200)
        self.assertEqual(guest.get(url).status_code,404)
        ministries.change(self.key,self.pk,2,"publish",confirmed=True)
        for route in (self.public,"/ministries/"):
            self.assertContains(guest.get(route),url)
        self.assertEqual(guest.get(url).status_code,200)
        ministries.change(self.key,self.pk,3,"save",self.data)
        self.assertEqual(self.upload(4).status_code,302)
        self.assertEqual(self.upload(4).status_code,400)
        self.assertEqual(EditorialImage.objects.count(),2)
        self.assertContains(guest.get(self.public),url)
        self.assertEqual(self.client.post(self.endpoint,dict(action="withdraw",target=image.public_id,
            generation=5,confirm="on"),secure=True).status_code,302)
        self.assertEqual(guest.get(url).status_code,404)
        self.assertNotContains(guest.get(self.public),url)
        ministries.change(self.key,self.pk,6,"publish",confirmed=True)
        self.assertContains(guest.get(self.public),"Мост")
        ministries.change(self.key,self.pk,7,"withdraw",confirmed=True)
        self.assertEqual(guest.get(self.public).status_code,404)

    def test_grant(self):
        PermissionGrant.objects.filter(capability="ministry.edit").delete()
        self.assertEqual(self.upload(1).status_code,403)
        self.assertFalse(EditorialImage.objects.exists())

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_publish_vs_remove(self):
        self.assertEqual(self.upload(1).status_code,302)
        barrier=Barrier(2)
        def run(action):
            try:
                barrier.wait(timeout=5)
                if action=="publish":
                    ministries.change(self.key,self.pk,2,"publish",confirmed=True)
                else:
                    ministry_covers.change(self.key,self.pk,Decision(dict(action="remove",generation=2)),Upload())
                return True
            except ValidationError:
                return False
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,["publish","remove"])),1)
        self.assertEqual(MinistryAudit.objects.filter(generation=3).count(),1)
