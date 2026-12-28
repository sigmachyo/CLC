from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.db import connection,close_old_connections
import csv
from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import TransactionTestCase,override_settings
from django.utils import timezone
from webauthn import generate_authentication_options

from apps.accounts.models import PermissionGrant,StaffSession
from apps.accounts.tests import SANDBOX
from . import exports,settlement,test_settlement
from .models import ExportAudit


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class ExportTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent

    def setUp(self):
        test_settlement.SettlementTests.setUp(self)
        self.url=f"/staff/payments/{self.meeting.public_id}/export/"
        self.today=timezone.localdate()
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)

    def grant(self):
        self.staff.factor_type="webauthn"
        self.staff.save(update_fields=["factor_type"])
        StaffSession.objects.filter(pk=self.key).update(method="webauthn")
        return PermissionGrant.objects.create(staff=self.staff,capability="finance.export",scope_type="event",
            event=self.meeting.event,valid_from=self.now)

    def review(self):
        options=generate_authentication_options(rp_id="example.invalid")
        with patch.object(exports,"assertion_options",return_value=options):
            return exports.review(self.key,self.policy,self.today,self.today)["token"]

    def test_denied_and_revoked(self):
        self.assertEqual(self.client.get(self.url,secure=True).status_code,403)
        grant=self.grant()
        token=self.review()
        grant.revoked_at=timezone.now()
        grant.save(update_fields=["revoked_at"])
        with self.assertRaises(PermissionDenied):
            exports.confirm(self.key,self.policy,token,"invalid")
        self.assertFalse(ExportAudit.objects.exists())

    def test_period(self):
        self.grant()
        response=self.client.post(self.url,dict(first=self.today-timedelta(days=366),last=self.today),secure=True)
        self.assertEqual(response.status_code,400)
        yesterday=self.today-timedelta(days=1)
        result=exports.report(self.policy,yesterday,yesterday).decode("utf-8-sig")
        self.assertNotIn("10005",result)

    def test_one_use(self):
        self.grant()
        token=self.review()
        with patch.object(exports,"verify_assertion"):
            payload=exports.confirm(self.key,self.policy,token,"mock").decode("utf-8-sig")
            with self.assertRaises(PermissionDenied):
                exports.confirm(self.key,self.policy,token,"mock")
        self.assertEqual(ExportAudit.objects.count(),1)
        self.assertNotIn("guest@example.invalid",payload)
        self.assertNotIn(str(self.order.pk),payload)
        rows=list(csv.reader(payload.splitlines(),delimiter=";"))
        self.assertEqual(rows[1][6:11],["1","10005","10005","0","10005"])

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_racing_downloads(self):
        self.grant()
        token=self.review()
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return bool(exports.confirm(self.key,self.policy,token,"mock"))
            except PermissionDenied:
                return False
            finally:
                close_old_connections()
        with patch.object(exports,"verify_assertion"),ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,range(2))),1)
        self.assertEqual(ExportAudit.objects.count(),1)

    def test_expired_session(self):
        self.grant()
        token=self.review()
        StaffSession.objects.filter(pk=self.key).update(last_activity_at=self.now-timedelta(minutes=16),
            issued_at=self.now-timedelta(minutes=20),mfa_verified_at=self.now-timedelta(minutes=20))
        with self.assertRaises(PermissionDenied):
            exports.confirm(self.key,self.policy,token,"invalid")
        self.assertFalse(ExportAudit.objects.exists())
