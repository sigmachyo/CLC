from pathlib import Path
from tempfile import TemporaryDirectory
from django.test import TransactionTestCase, override_settings, Client
from django.urls import reverse
from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.content.test_covers import fixture
from apps.content.models import EditorialImage
from . import test_editorial
from .editorial import mutate


@override_settings(**SANDBOX)
class EventCovers(TransactionTestCase):
    def setUp(self):
        test_editorial.EventEditorTests.setUp(self)
        self.enterContext(override_settings(EDITORIAL_STORAGE=Path(self.enterContext(TemporaryDirectory()))))
        self.event = test_editorial.EventEditorTests.save(self)
        self.url = reverse("event_cover_update",args=["test"])

    def add(self):
        return self.client.post(self.url,dict(action="add",generation=1,image=fixture(),
            alt="Зал",perpetual="on",own="on",rights_ref="TEST"),secure=True)

    def test_scoped_cover(self):
        other = mutate(self.key,"other",0,"save",data=self.data.copy(),create=True)
        grant = PermissionGrant.objects.get(staff=self.staff,capability="event.manage")
        grant.scope_type = "event"
        grant.event = other
        grant.save()
        self.assertEqual(self.add().status_code,403)
        grant.event = self.event
        grant.save()
        self.assertEqual(self.add().status_code,302)
        image = EditorialImage.objects.get()
        public = reverse("event_cover_public",args=["test",image.public_id])
        guest = Client()
        self.assertEqual(guest.get(public).status_code,404)
        self.assertContains(self.client.get("/staff/events/item/test/",secure=True),"Зал")
        self.assertContains(self.client.get("/staff/events/item/test/1/",secure=True),
            reverse("event_cover_preview",args=["test",1]))
        mutate(self.key,"test",2,"publish",number=1)
        self.assertContains(guest.get("/events/test/"),public)
        self.assertEqual(guest.get(public).status_code,200)
        self.assertEqual(guest.get(public.replace("/test/","/other/")).status_code,404)
        result = self.client.post(self.url,dict(action="withdraw",target=image.public_id,
            generation=3,confirm="on"),secure=True)
        self.assertEqual(result.status_code,302)
        self.assertEqual(guest.get(public).status_code,404)
        self.assertNotContains(guest.get("/events/test/"),public)
        self.assertContains(self.client.get("/staff/events/",secure=True),"Обложка снята после отзыва прав")

    def test_withdrawal_blocks_scheduled_release(self):
        from datetime import timedelta
        from unittest.mock import patch
        from .editorial import activate
        self.assertEqual(self.add().status_code,302)
        image = EditorialImage.objects.get()
        due = self.now + timedelta(hours=1)
        mutate(self.key,"test",2,"publish",number=1,due=due)
        revision = self.event.versions.get(phase="scheduled")
        self.assertEqual(self.client.post(self.url,dict(action="withdraw",target=image.public_id,
            generation=3,confirm="on"),secure=True).status_code,302)
        with patch("apps.events.editorial.timezone.now",return_value=due):
            self.assertFalse(activate(revision.pk))
        revision.refresh_from_db()
        self.assertEqual(revision.phase,"blocked")
        self.assertFalse(self.event.occurrences.exists())

    def test_cannot_schedule_after_expiry(self):
        from datetime import timedelta
        from django.core.exceptions import ValidationError
        self.assertEqual(self.add().status_code,302)
        until = self.now + timedelta(hours=1)
        EditorialImage.objects.update(rights_until=until)
        with self.assertRaises(ValidationError):
            mutate(self.key,"test",2,"publish",number=1,due=until)
        self.assertTrue(self.event.versions.filter(phase="draft").exists())
