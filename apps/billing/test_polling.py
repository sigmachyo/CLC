from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection,DatabaseError
from django.test import TransactionTestCase,override_settings

from apps.accounts.tests import SANDBOX
from apps.core.jobs import claim_job,execute_claim,fail_claim
from apps.core.models import Job
from apps.registration.models import Ticket
from . import test_settlement,settlement,checkout
from .models import PaymentCheck,ReceiptFact
from .polling import enqueue


@skipUnless(connection.vendor=="postgresql","worker leases")
@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class PollingTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent
    setUp=test_settlement.SettlementTests.setUp

    def test_expired_worker_and_recovery(self):
        job=Job.objects.get(kind="payment.check")
        self.assertEqual(enqueue(self.order.attempt),job)
        now=job.available_at
        with override_settings(ENABLE_FINANCE_SANDBOX=False):
            self.assertIsNone(claim_job(now))
        old=claim_job(now)
        now+=timedelta(seconds=31)
        current=claim_job(now)
        self.assertFalse(execute_claim(old,now))
        self.assertTrue(execute_claim(current,now))
        job.refresh_from_db()
        self.assertEqual(job.state,"queued")
        self.assertGreater(job.available_at,now)
        settlement.simulate(self.pk,"success")
        now=job.available_at
        claim=claim_job(now)
        with patch("apps.billing.checkout.issue",side_effect=DatabaseError),self.assertRaises(DatabaseError):
            execute_claim(claim,now)
        self.assertFalse(ReceiptFact.objects.exists())
        self.assertTrue(fail_claim(claim,now))
        job.refresh_from_db()
        now=job.available_at
        self.assertTrue(execute_claim(claim_job(now),now))
        self.assertEqual(Ticket.objects.count(),1)
        self.assertEqual(PaymentCheck.objects.count(),2)
        job.refresh_from_db()
        self.assertEqual(job.state,"done")

    def test_exhaustion_holds_quota(self):
        job=Job.objects.get(kind="payment.check")
        for _ in range(job.max_attempts):
            now=job.available_at
            self.assertTrue(execute_claim(claim_job(now),now))
            job.refresh_from_db()
        self.assertEqual(job.failure_code,"payment_review")
        self.assertEqual(job.state,"failed")
        self.assertEqual(checkout.reserved_count(self.policy),1)
        self.assertFalse(Ticket.objects.exists())
