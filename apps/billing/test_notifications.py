from unittest import skipUnless
from django.core import mail
from django.db import connection
from django.test import TransactionTestCase,override_settings
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.core.jobs import claim_job,execute_claim
from apps.registration.models import Booking
from . import test_settlement,settlement,notifications
from .models import DeliveryIntent


@skipUnless(connection.vendor=="postgresql","worker leases")
@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class NoticeTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent

    def setUp(self):
        test_settlement.SettlementTests.setUp(self)
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)
        self.order.refresh_from_db()
        self.notice=DeliveryIntent.objects.get()
        mail.outbox.clear()

    def run_job(self):
        now=timezone.now()
        claim=claim_job(now)
        self.assertEqual(claim.job_id,self.notice.job_id)
        self.assertTrue(execute_claim(claim,now))
        self.assertFalse(execute_claim(claim,now))
        self.notice.refresh_from_db()
        self.assertEqual(mail.outbox,[])

    def test_once(self):
        self.assertEqual(notifications.enqueue(self.order).pk,self.notice.job_id)
        self.run_job()
        self.assertIsNotNone(self.notice.simulated_at)
        self.assertIsNone(self.notice.suppressed_at)
        for part in notifications.render_confirmation():
            self.assertIn("https://kclc.example.invalid/tickets/",part)
            for value in (str(self.order.pk),str(self.order.booking_id),self.order.booking.email):
                self.assertNotIn(value,part)

    def test_changed_contact(self):
        Booking.objects.filter(pk=self.order.booking_id).update(email="new@example.invalid")
        self.run_job()
        self.assertIsNone(self.notice.simulated_at)
        self.assertIsNotNone(self.notice.suppressed_at)

    def test_withdrawn_event(self):
        self.meeting.event.status="hidden"
        self.meeting.event.save(update_fields=["status"])
        self.run_job()
        self.assertIsNotNone(self.notice.suppressed_at)
        self.assertIsNone(self.notice.simulated_at)
