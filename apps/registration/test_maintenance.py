from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import skipUnless
from uuid import uuid4

from django.core import mail
from django.db import transaction,connection,close_old_connections
from django.test import TransactionTestCase,override_settings
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.core.jobs import schedule_auth_cleanup,claim_job,execute_claim
from . import test_tickets,recovery
from .maintenance import cleanup
from .models import BookingAccess,GuestProof,Recovery,Ticket


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class GuestCleanupTests(TransactionTestCase):
    proof=test_tickets.TicketTests.proof
    setUp=test_tickets.TicketTests.setUp

    def test_limit(self):
        for _ in range(3):
            recovery.start(uuid4(),self.email)
        now=timezone.now()+timedelta(days=1)
        with self.assertRaises(ValueError):
            cleanup(now,0)
        cleanup(now,limit=1)
        self.assertEqual(Recovery.objects.count(),2)
        self.assertFalse(GuestProof.objects.exists())
        self.assertEqual(Ticket.objects.count(),2)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_skip_busy_and_expire_later(self):
        browser=uuid4()
        pk=recovery.start(browser,self.email)
        recovery.verify(pk,browser,mail.outbox[-1].body.split()[-1])
        self.assertTrue(BookingAccess.objects.exists())
        future=timezone.now()+timedelta(hours=1)
        def run():
            try:
                return cleanup(future)
            finally:
                close_old_connections()
        with transaction.atomic():
            Recovery.objects.select_for_update().get(pk=pk)
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertEqual(pool.submit(run).result(timeout=5),1)
            self.assertTrue(BookingAccess.objects.exists())
        job=schedule_auth_cleanup(future)
        claim=claim_job(future)
        self.assertEqual(claim.job_id,job.pk)
        self.assertTrue(execute_claim(claim,future))
        self.assertFalse(Recovery.objects.exists())
        self.assertFalse(BookingAccess.objects.exists())
        self.assertEqual(Ticket.objects.count(),2)
