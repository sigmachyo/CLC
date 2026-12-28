from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.core import mail
from django.core.management import call_command
from django.db import connection,close_old_connections
from django.test import TransactionTestCase,override_settings,Client
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from . import recovery,test_tickets,services
from .models import BookingAccess,Recovery


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class RecoveryTests(TransactionTestCase):
    setUp=test_tickets.TicketTests.setUp
    proof=test_tickets.TicketTests.proof
    find="/tickets/find/"

    def test_isolation_and_expiry(self):
        client=Client()
        result=client.post(self.find,dict(email=self.email,operation=self.booking.pk),secure=True)
        self.assertEqual(result.status_code,302)
        code=mail.outbox[-1].body.split()[-1]
        self.assertEqual(Client().post(result.url,dict(code=code),secure=True).status_code,404)
        self.assertNotContains(client.get(result.url,secure=True),self.meeting.event.title)
        self.assertEqual(client.get(self.base,secure=True).status_code,404)
        self.assertEqual(client.post(result.url,dict(code=code),secure=True).status_code,302)
        self.assertContains(client.get(result.url,secure=True),self.meeting.event.title)
        self.assertFalse(Recovery.objects.get().email)
        self.assertEqual(client.get(self.base+"1.pdf",secure=True).status_code,200)
        receipt=f"/join/receipt/{self.booking.pk}/"
        self.assertContains(client.get(receipt,secure=True),"Запись подтверждена")
        Recovery.objects.update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(client.get(self.base,secure=True).status_code,404)
        self.assertEqual(client.get(receipt,secure=True).status_code,404)
        call_command("cleanup_guest_proofs",verbosity=0)
        self.assertFalse(BookingAccess.objects.exists())

    def test_unknown_and_missing_number(self):
        for email,number,expected in [(self.email,uuid4(),0),("other@example.invalid",self.booking.pk,0),
                                      (self.email,None,1)]:
            browser=uuid4()
            pk=recovery.start(browser,email,number)
            code=mail.outbox[-1].body.split()[-1]
            self.assertFalse(recovery.owned(browser).exists())
            self.assertTrue(recovery.verify(pk,browser,code))
            self.assertFalse(recovery.verify(pk,browser,code))
            self.assertEqual(recovery.owned(browser).count(),expected)
        services.cancel(self.booking.pk,self.ticket.participant_id,browser)
        self.ticket.refresh_from_db()
        self.assertIsNotNone(self.ticket.revoked_at)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_concurrent_recovery(self):
        browser=uuid4()
        pk=recovery.start(browser,self.email)
        code=mail.outbox[-1].body.split()[-1]
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return recovery.verify(pk,browser,code)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,range(2))),1)
        self.assertEqual(BookingAccess.objects.count(),1)
