from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import skipUnless
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, close_old_connections
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.accounts.tests import SANDBOX
from . import covers, test_notices
from .models import EditorialImage
from .notices import mutate


def fixture():
    stream = BytesIO()
    exif = Image.Exif()
    exif[270] = "private-marker"
    Image.new("RGB", (1920,960), "orange").save(stream, "JPEG", exif=exif)
    return SimpleUploadedFile("opaque.jpg", stream.getvalue(), "image/jpeg")


@override_settings(**SANDBOX)
class CoverTests(TransactionTestCase):
    endpoint = "/staff/notices/item/sample/cover/"
    fields = dict(alt="Восход", rights_ref="OWN-1", perpetual="on",own="on")

    def setUp(self):
        test_notices.NoticeTests.setUp(self)
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.enterContext(override_settings(EDITORIAL_STORAGE=Path(root.name)))
        self.item = test_notices.NoticeTests.save(self)

    def upload(self):
        result = self.client.post(self.endpoint, dict(self.fields, image=fixture(), generation=1, action="add"), secure=True)
        self.assertEqual(result.status_code,302)
        image = EditorialImage.objects.get()
        self.url = reverse("cover_public",args=["sample", image.public_id])
        return image

    def test_release_and_withdraw(self):
        image = self.upload()
        self.assertEqual((image.width,image.height),(1600,800))
        guest = Client()
        self.assertEqual(guest.get(self.url).status_code,404)
        preview = "/staff/notices/item/sample/1/cover/"
        self.assertNotEqual(guest.get(preview, secure=True).status_code,200)
        data = self.client.get(preview,secure=True).content
        self.assertNotIn(b"private-marker",data)
        self.assertTrue(data.startswith(b"\xff\xd8"))
        mutate(self.key,"sample",2,"release",number=1)
        self.assertContains(guest.get("/"),self.url)
        response = guest.get(self.url)
        self.assertEqual(response.content,data)
        self.assertIn("no-store",response["Cache-Control"])
        self.assertContains(self.client.get(self.endpoint[:-6],secure=True),"OWN-1")
        result = self.client.post(self.endpoint,dict(action="withdraw",target=image.public_id,
            generation=3,confirm="on"),secure=True)
        self.assertEqual(result.status_code,302)
        self.assertEqual(guest.get(self.url).status_code,404)
        self.assertNotContains(guest.get("/"),self.url)
        self.assertContains(guest.get("/"),self.data["title"])
        mutate(self.key,"sample",4,"restore",number=1)
        with self.assertRaises(ValidationError):
            mutate(self.key,"sample",5,"release",number=2)
        covers.change(self.key,"sample",5,"remove")
        mutate(self.key,"sample",6,"release",number=2)

    def test_invalid_or_damaged(self):
        for file in (SimpleUploadedFile("x.jpg",b"<svg/>","image/jpeg"),fixture()):
            if file.size > 100:
                file.content_type = "image/png"
            self.assertEqual(self.client.post(self.endpoint,dict(self.fields,image=file,
                action="add",generation=1),secure=True).status_code,400)
        self.assertFalse(EditorialImage.objects.exists())
        image = self.upload()
        covers.path(image).write_bytes(b"damage")
        with self.assertRaises(ValidationError):
            mutate(self.key,"sample",2,"release",number=1)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_competing_uploads(self):
        barrier = Barrier(2)
        def run(_):
            try:
                upload = covers.Upload(self.fields, {"image":fixture()})
                barrier.wait(timeout=5)
                covers.change(self.key,"sample",1,"add",upload=upload)
                return True
            except ValidationError:
                return False
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,range(2))),1)
        image = EditorialImage.objects.get()
        self.assertEqual(list(covers.path(image).parent.glob("*.jpg")),[covers.path(image)])

    def test_quota_and_orphans(self):
        import os
        from .storage import orphans, volume
        with override_settings(EDITORIAL_QUOTA_BYTES=100):
            self.assertEqual(self.client.post(self.endpoint,dict(self.fields,image=fixture(),
                action="add",generation=1),secure=True).status_code,400)
        self.assertFalse(EditorialImage.objects.exists())
        image = self.upload()
        kept = covers.path(image)
        root = kept.parent
        stale = root / ("f"*32 + ".jpg")
        fresh = root / ("a"*32 + ".jpg")
        unknown = root / "other.jpg"
        fresh.write_bytes(b"x")
        for file in (stale, unknown):
            file.write_bytes(b"x")
        for file in (stale, unknown, kept):
            os.utime(file,(1,1))
        with volume(), self.assertRaises(ValidationError):
            orphans(True)
        self.assertEqual(orphans(),1)
        self.assertTrue(stale.exists())
        self.assertEqual(orphans(True),1)
        self.assertEqual(orphans(True),0)
        self.assertTrue(unknown.exists() and fresh.exists() and kept.exists())

    def test_expiry_boundary(self):
        from datetime import timedelta
        from unittest.mock import patch
        from django.utils import timezone
        from django.db import IntegrityError, transaction
        until = timezone.localtime().replace(second=0,microsecond=0) + timedelta(hours=1)
        self.fields = dict(self.fields,perpetual=False,rights_until=until.strftime("%Y-%m-%dT%H:%M"))
        image = self.upload()
        self.assertEqual(image.rights_until,until)
        self.assertNotContains(self.client.get("/staff/notices/",secure=True),"Обложка исчезнет")
        with self.assertRaises(IntegrityError), transaction.atomic():
            EditorialImage.objects.update(rights_until=image.created_at)
        mutate(self.key,"sample",2,"release",number=1)
        guest = Client()
        self.assertContains(self.client.get("/staff/notices/",secure=True),"Обложка исчезнет")
        self.assertNotContains(guest.get("/"),"Обложка исчезнет")
        with patch("django.utils.timezone.now",return_value=until-timedelta(seconds=1)):
            self.assertEqual(guest.get(self.url).status_code,200)
        with patch("django.utils.timezone.now",return_value=until):
            self.assertEqual(guest.get(self.url).status_code,404)
            self.assertNotContains(guest.get("/"),self.url)
            self.assertContains(guest.get("/"),self.data["title"])

    def test_explicit_rights(self):
        for fields in ({"perpetual":False},{"rights_until":"2090-01-01T10:00"},
                       {"perpetual":False,"rights_until":"2000-01-01T10:00"}):
            self.assertFalse(covers.Upload(dict(self.fields,**fields),{"image":fixture()}).is_valid())

    def test_auditor_can_trace_replacement_without_content(self):
        from django.utils import timezone
        from django.db import IntegrityError, transaction
        from apps.accounts.models import PermissionGrant, StaffSession
        from .models import CoverAudit
        first = self.upload()
        self.assertEqual(self.client.post(self.endpoint, dict(self.fields, image=fixture(),
            generation=2, action="add"), secure=True).status_code,302)
        entry = CoverAudit.objects.get(generation=3)
        self.assertEqual(entry.replaced,first.public_id)
        self.assertNotEqual(entry.image,entry.replaced)
        self.assertEqual(entry.announcement,self.item)
        with self.assertRaises(IntegrityError),transaction.atomic():
            CoverAudit.objects.filter(pk=entry.pk).update(announcement=None)
        with self.assertRaises(IntegrityError),transaction.atomic():
            CoverAudit.objects.filter(pk=entry.pk).update(replaced=entry.image)
        self.staff.factor_type="webauthn"
        self.staff.save(update_fields=["factor_type"])
        StaffSession.objects.filter(pk=self.key).update(method="webauthn")
        payload=dict(journal="cover",action="cover.add",days=7,actor=str(entry.actor))
        def journal():
            return self.client.post("/staff/audit/",payload,secure=True)
        self.assertEqual(journal().status_code,404)
        PermissionGrant.objects.create(staff=self.staff,capability="audit.view",
            scope_type="global",valid_from=timezone.now())
        page=journal()
        for value in (str(first.public_id),str(entry.image),"Заменённый ресурс"):
            self.assertContains(page,value)
        for value in (str(first.file_key),first.rights_ref,first.alt,first.digest):
            self.assertNotContains(page,value)
        payload["image"]=str(first.public_id)
        self.assertEqual(len(journal().context["rows"]),2)
        payload["image"]=str(entry.image)
        self.assertEqual(len(journal().context["rows"]),1)
        payload["action"]="cover.withdraw"
        self.assertFalse(journal().context["rows"])

    def test_audit_failure_rolls_back_file_and_draft(self):
        from unittest.mock import patch
        from django.conf import settings
        from .models import CoverAudit
        upload = covers.Upload(self.fields,{"image":fixture()})
        with patch.object(CoverAudit.objects,"create",side_effect=RuntimeError("test rollback")):
            with self.assertRaises(RuntimeError):
                covers.change(self.key,"sample",1,"add",upload=upload)
        self.item.refresh_from_db()
        self.assertEqual(self.item.generation,1)
        self.assertFalse(self.item.versions.get().cover_id)
        self.assertFalse(EditorialImage.objects.exists())
        self.assertFalse(list(settings.EDITORIAL_STORAGE.glob("*.jpg")))
