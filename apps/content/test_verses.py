from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from PIL import Image
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, close_old_connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from . import test_cms, verses, verse_images
from .models import Verse, VerseDay, VerseAudit


@override_settings(**SANDBOX)
class VerseTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        for capability in ('verse.edit', 'verse.manage'):
            PermissionGrant.objects.create(staff=self.staff,capability=capability,scope_type="global",
                                           valid_from=timezone.now())
        self.today = timezone.localdate()
        self.data = dict(text="Вымышленная строка для теста.", reference="Образец 1", passage="sample",
            translation="Тестовый перевод",attribution="Учебный пример",source="Синтетическая запись",
            valid_from=self.today.isoformat())
        store = TemporaryDirectory()
        self.addCleanup(store.cleanup)
        cfg = override_settings(VERSE_STORAGE=Path(store.name))
        cfg.enable()
        self.addCleanup(cfg.disable)

    def approved(self, i):
        item = verses.create(self.key,dict(self.data,passage=f"part-{i}",reference=f"Образец {i}"))
        return verses.decide(self.key,item.pk,1,"approve",True)

    def test_ssr_and_private_export(self):
        url = "/staff/verses/"
        self.assertEqual(self.client.post(url,dict(self.data,action="save"),secure=True).status_code,302)
        verse = Verse.objects.get()
        self.assertEqual(verses.plan(),0)
        self.assertContains(self.client.get(url,secure=True),"На проверке")
        self.assertEqual(self.client.post(url,dict(action="approve",pk=verse.pk,version=1,confirm="on"),
                                          secure=True).status_code,302)
        self.assertEqual(verses.plan(),8)
        self.assertEqual(verses.plan(),0)
        item = verses.published(self.today)
        self.assertNotContains(self.client.get("/verse/"),"Сохранить изображение")
        self.assertTrue(verse_images.prepare(item))
        item.refresh_from_db()
        self.assertFalse(verse_images.prepare(item))
        self.assertContains(self.client.get("/verse/"),"Сохранить изображение")
        future = self.today+timedelta(days=1)
        self.assertEqual(self.client.get(f"/verse/{future}/").status_code,404)
        image = f"/verse/{self.today}/1.jpg"
        data = b"".join(self.client.get(image).streaming_content)
        self.assertEqual(Image.open(BytesIO(data)).size,(1080,1350))
        self.assertLessEqual(len(data),512000)
        verses.decide(self.key,verse.pk,2,"revoke",True)
        self.assertEqual(self.client.get(image).status_code,404)
        self.assertNotContains(self.client.get("/verse/"),verse.text)
        self.assertEqual(self.client.get(f"/verse/{self.today}/").status_code,404)

    def test_rotation_manual_and_reserve(self):
        pool = [self.approved(i) for i in range(8)]
        verses.plan()
        self.assertEqual(VerseDay.objects.values("verse__passage").distinct().count(),8)
        stale = verses.published(self.today)
        manual = verses.manual(self.key,self.today,pool[-1].pk,1,True)
        self.assertFalse(verse_images.prepare(stale))
        with self.assertRaises(ValidationError):
            verses.manual(self.key,self.today,pool[0].pk,1,True)
        self.assertEqual(verses.plan(),0)
        self.assertEqual(verses.published(self.today).revision,manual.revision)
        verses.decide(self.key,pool[-1].pk,2,"revoke",True)
        self.assertGreater(verses.plan(),0)
        self.assertEqual(verses.published(self.today).origin,"reserve")

    def test_disabled_and_midnight(self):
        item = self.approved(0)
        verses.plan()
        verses.decide(self.key,item.pk,2,"disable",True)
        tomorrow = self.today+timedelta(days=1)
        with patch("django.utils.timezone.localdate",return_value=tomorrow):
            self.assertIsNone(verses.published(tomorrow))
            self.assertIsNotNone(verses.published(self.today))
        PermissionGrant.objects.filter(capability="verse.manage").delete()
        with self.assertRaises(PermissionDenied):
            verses.decide(self.key,item.pk,3,"revoke",True)

    @skipUnless(connection.vendor=="postgresql","advisory lock")
    def test_two_planners(self):
        self.approved(0)
        self.approved(1)
        barrier = Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return verses.plan()
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(run,range(2))),[0,8])
        self.assertEqual(VerseAudit.objects.filter(action="auto").count(),8)
