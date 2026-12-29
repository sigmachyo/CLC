import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError,close_old_connections,connection
from django.test import Client,TransactionTestCase,override_settings
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.core.jobs import claim_job,execute_claim,fail_claim
from apps.core.models import Job
from apps.registration.models import Ticket
from . import settlement,test_settlement
from .models import PaymentSignal,PaymentCheck


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class InboxTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent
    endpoint="/sandbox/payments/signal/"

    def setUp(self):
        test_settlement.SettlementTests.setUp(self)
        self.token=secrets.token_urlsafe(40)
        self.enterContext(override_settings(SANDBOX_SIGNAL_TOKEN=self.token))
        self.data=dict(event_id=str(uuid4()),event="payment.succeeded",external_id=str(self.order.attempt.external_id))

    def send(self,data=None,**kwargs):
        options=dict(secure=True,content_type="application/json",HTTP_AUTHORIZATION="Bearer "+self.token)
        options.update(kwargs)
        return Client(enforce_csrf_checks=True).post(self.endpoint,self.data if data is None else data,**options).status_code

    def test_gate_and_payload(self):
        self.assertEqual(self.send(secure=False),404)
        self.assertEqual(self.send(REMOTE_ADDR="192.0.2.1"),404)
        self.assertEqual(self.send(HTTP_AUTHORIZATION=""),403)
        with override_settings(SANDBOX_SIGNAL_TOKEN=""):
            self.assertEqual(self.send(),404)
        self.assertEqual(self.send("x"*1025),413)
        self.assertEqual(self.send("{}",content_type="text/plain"),415)
        for data in (dict(self.data,event="other"),dict(self.data,value=1),dict(self.data,event_id=None),
                     "[]",'{"event":"payment.canceled","event":"payment.succeeded"}'):
            self.assertEqual(self.send(data),400)
        self.assertFalse(PaymentSignal.objects.exists())

    def test_rollback_and_reuse(self):
        with patch.object(PaymentSignal.objects,"get_or_create",side_effect=DatabaseError):
            self.assertEqual(self.send(),503)
        self.assertFalse(Job.objects.filter(kind="payment.signal").exists())
        self.assertEqual(self.send(),200)
        self.assertEqual(self.send(dict(self.data,external_id=str(uuid4()))),409)
        self.assertEqual(PaymentSignal.objects.count(),1)
        self.assertFalse(Ticket.objects.exists())

    @skipUnless(connection.vendor=="postgresql","worker leases")
    def test_reorder(self):
        self.assertEqual(self.send(),200)
        self.assertTrue(execute_claim(claim_job()))
        self.assertEqual(PaymentSignal.objects.get().verification.result,"unknown")
        self.assertFalse(Ticket.objects.exists())
        settlement.simulate(self.pk,"success")
        self.assertEqual(self.send(dict(self.data,event="payment.canceled",event_id=str(uuid4()))),200)
        self.assertTrue(execute_claim(claim_job()))
        self.assertEqual(Ticket.objects.count(),1)
        self.assertEqual(self.send(),200)
        self.assertEqual(PaymentCheck.objects.count(),2)

    @skipUnless(connection.vendor=="postgresql","worker leases")
    def test_unmatched(self):
        self.assertEqual(self.send(dict(self.data,external_id=str(uuid4()))),200)
        execute_claim(claim_job())
        self.assertTrue(PaymentSignal.objects.get().unmatched)
        self.assertFalse(PaymentCheck.objects.exists())

    @skipUnless(connection.vendor=="postgresql","worker leases")
    def test_concurrent_retry(self):
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return self.send()
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(run,range(2))),[200,200])
        signal=PaymentSignal.objects.get()
        self.assertEqual(Job.objects.filter(kind="payment.signal").count(),1)
        settlement.simulate(self.pk,"success")
        now=timezone.now()
        claim=claim_job(now)
        with patch("apps.billing.checkout.issue",side_effect=DatabaseError),self.assertRaises(DatabaseError):
            execute_claim(claim,now)
        self.assertTrue(fail_claim(claim,now))
        signal.refresh_from_db()
        self.assertIsNone(signal.processed_at)
        self.assertFalse(PaymentCheck.objects.exists())
        signal.job.refresh_from_db()
        due=signal.job.available_at
        retry=claim_job(due)
        if retry.job_id!=signal.job_id:
            execute_claim(retry,due)
            retry=claim_job(due)
        self.assertTrue(execute_claim(retry,due))
        signal.refresh_from_db()
        self.assertEqual(signal.verification.result,"success")
        self.assertEqual(Ticket.objects.count(),1)

    @skipUnless(connection.vendor=="postgresql","worker leases")
    def test_rematch_and_scoped_dashboard(self):
        from django.core.management import call_command
        from apps.accounts.models import PermissionGrant
        from .models import Attempt
        external=uuid4()
        self.assertEqual(self.send(dict(self.data,external_id=str(external))),200)
        execute_claim(claim_job())
        PermissionGrant.objects.create(staff=self.staff,capability="finance.reconcile",scope_type="event",
            event=self.meeting.event,valid_from=self.now)
        text="Есть уведомления без совпадения"
        self.assertNotContains(self.client.get("/manage/",secure=True),text)
        PermissionGrant.objects.create(staff=self.staff,capability="finance.reconcile",scope_type="global",
            valid_from=self.now)
        self.assertContains(self.client.get("/manage/",secure=True),text)
        call_command("rematch_signals")
        self.assertTrue(PaymentSignal.objects.get().unmatched)
        Attempt.objects.filter(pk=self.pk).update(external_id=external)
        settlement.simulate(self.pk,"success")
        call_command("rematch_signals")
        call_command("rematch_signals")
        self.assertEqual(Ticket.objects.count(),1)
        self.assertEqual(PaymentCheck.objects.count(),1)
        self.assertNotContains(self.client.get("/manage/",secure=True),text)
