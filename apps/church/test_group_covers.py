from pathlib import Path
from tempfile import TemporaryDirectory
from django.test import TransactionTestCase, override_settings, Client
from django.urls import reverse
from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.content.test_covers import fixture
from apps.content.models import EditorialImage
from . import test_groups, groups
from .models import GroupAudit


@override_settings(**SANDBOX)
class GroupCoverTests(TransactionTestCase):
    def setUp(self):
        test_groups.GroupTests.setUp(self)
        self.enterContext(override_settings(EDITORIAL_STORAGE=Path(self.enterContext(TemporaryDirectory()))))
        groups.change(self.key,self.pk,0,"save",self.data)

    def upload(self, **kw):
        fields = dict(action="add",generation=1,alt="Нейтральный пейзаж",rights_ref="TEST",
            image=fixture(),privacy="on",perpetual="on",own="on")
        fields.update(kw)
        return self.client.post(self.url+"cover/", fields, secure=True)

    def test_visibility(self):
        self.assertEqual(self.upload(privacy="").status_code,400)
        self.assertEqual(self.upload(alt="person@example.invalid").status_code,400)
        self.assertFalse(EditorialImage.objects.exists())
        self.assertEqual(self.upload().status_code,302)
        image = EditorialImage.objects.get()
        url = reverse("group_image",args=[self.pk,image.public_id])
        preview = reverse("group_preview_image",args=[self.pk,image.public_id])
        guest = Client()
        self.assertContains(self.client.get(self.url,secure=True),preview)
        self.assertEqual(self.client.get(preview,secure=True).status_code,200)
        self.assertNotEqual(guest.get(preview,secure=True).status_code,200)
        self.assertEqual(guest.get(url).status_code,404)
        groups.change(self.key,self.pk,2,"publish",confirmed=True)
        for route in (self.public,"/home-meet/"):
            self.assertContains(guest.get(route),url)
        self.assertEqual(guest.get(url).status_code,200)
        groups.change(self.key,self.pk,3,"pause",confirmed=True)
        self.assertEqual(guest.get(url).status_code,404)
        groups.change(self.key,self.pk,4,"resume",confirmed=True)
        self.assertEqual(guest.get(url).status_code,200)
        self.general.approved=False
        self.general.save()
        self.assertEqual(guest.get(url).status_code,404)
        self.assertTrue(GroupAudit.objects.filter(action="cover.add").exists())

    def test_ministry_permission_is_insufficient(self):
        from django.utils import timezone
        PermissionGrant.objects.filter(capability="groups.edit").delete()
        PermissionGrant.objects.create(staff=self.staff,capability="ministry.edit",scope_type="global",
            valid_from=timezone.now())
        self.assertEqual(self.upload().status_code,403)
