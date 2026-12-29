from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, close_old_connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant, StaffSession
from apps.content import test_cms
from apps.events.services import create_one_off
from .models import BroadcastSource, BroadcastAudit
from . import live


@override_settings(**SANDBOX)
class LiveTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        self.staff.factor_type="webauthn"
        self.staff.save()
        StaffSession.objects.filter(pk=self.key).update(method="webauthn")
        now=timezone.now()
        for cap in ("live.configure","live.override"):
            PermissionGrant.objects.create(staff=self.staff,capability=cap,scope_type="global",valid_from=now)
        self.meeting=create_one_off(slug="test",title="Тестовая встреча",status="published",
            starts_at=now-timedelta(minutes=1),ends_at=now+timedelta(hours=1))
        self.binding=["youtube","test0000000",5]

    def review(self,action,source=None,binding=None):
        from webauthn import generate_authentication_options
        with patch.object(live,"assertion_options",return_value=generate_authentication_options(rp_id="localhost")):
            return live.review(self.key,action,self.meeting,source,binding)["token"]

    def confirm(self,action,source=None,binding=None):
        token=self.review(action,source,binding)
        with patch.object(live,"verify_assertion"):
            return live.confirm(self.key,token,"test")

    def test_schedule_is_not_live_and_expiry(self):
        row=self.confirm("bind",binding=self.binding)
        self.assertIsNone(live.snapshot())
        self.assertNotContains(self.client.get("/"),"В эфире")
        token=self.review("live",row.pk)
        with self.assertRaises(ValidationError):
            live.confirm(self.key,token,"invalid")
        with patch.object(live,"verify_assertion"):
            updated=live.confirm(self.key,token,"test")
            with self.assertRaises(ValidationError):
                live.confirm(self.key,token,"test")
        self.assertContains(self.client.get("/live/"),"В эфире")
        self.assertContains(self.client.get("/"),"В эфире")
        self.assertIsNone(live.snapshot(updated.expires_at))
        self.meeting.revision+=1
        self.meeting.save()
        self.assertIsNone(live.snapshot())
        self.assertEqual(BroadcastAudit.objects.count(),2)

    def test_fallback_and_hide(self):
        primary=self.confirm("bind",binding=self.binding)
        second=self.confirm("bind",binding=["rutube","a"*32,10])
        self.confirm("live",primary.pk)
        self.confirm("live",second.pk)
        self.assertEqual(live.snapshot()["sources"][0]["name"],"YouTube")
        self.confirm("ended",primary.pk)
        self.assertEqual(live.snapshot()["sources"][0]["name"],"RUTUBE")
        self.confirm("hide",second.pk)
        self.assertIsNone(live.snapshot())

    def test_revoked_after_review(self):
        token=self.review("bind",binding=self.binding)
        PermissionGrant.objects.filter(capability="live.configure").delete()
        with self.assertRaises(PermissionDenied):
            live.confirm(self.key,token,"test")
        self.assertFalse(BroadcastSource.objects.exists())

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_parallel_confirmations(self):
        token=self.review("bind",binding=self.binding)
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return live.confirm(self.key,token,"test")
            except ValidationError:
                return None
            finally:
                close_old_connections()
        with patch.object(live,"verify_assertion"),ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,range(2))),1)
        self.assertEqual(BroadcastSource.objects.count(),1)

    def test_one_extension_and_early_end(self):
        row = self.confirm("bind", binding=self.binding)
        current = self.confirm("live", row.pk)
        self.assertEqual(current.expires_at-current.observed_at, timedelta(hours=4))
        with self.assertRaises(ValidationError):
            self.review("live", row.pk)
        extended = self.confirm("extend", row.pk)
        self.assertEqual(extended.expires_at-current.observed_at, timedelta(hours=5))
        self.assertIsNone(live.snapshot(extended.expires_at))
        with self.assertRaises(ValidationError):
            self.review("extend", row.pk)
        self.confirm("ended", row.pk)
        self.assertIsNone(live.snapshot())
        self.assertEqual(BroadcastAudit.objects.filter(action="extend").count(), 1)

    def test_expiry_between_review_and_confirmation(self):
        row = self.confirm("bind", binding=self.binding)
        current = self.confirm("live", row.pk)
        token = self.review("extend", row.pk)
        BroadcastSource.objects.filter(pk=row.pk).update(
            observed_at=current.observed_at-timedelta(hours=5),
            expires_at=current.expires_at-timedelta(hours=5))
        with patch.object(live,"verify_assertion"), self.assertRaises(ValidationError):
            live.confirm(self.key, token, "test")
        self.assertIsNone(live.snapshot())
