from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.db import connection,close_old_connections
from django.test import TransactionTestCase,override_settings

from apps.accounts.models import PermissionGrant
from apps.accounts.tests import SANDBOX
from apps.registration.models import Ticket
from . import test_checkout,checkout
from .models import DeliveryIntent,PaymentCheck
from .settlement import check,simulate


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class SettlementTests(TransactionTestCase):
    rate=test_checkout.CheckoutTests.rate
    intent=test_checkout.CheckoutTests.intent

    def setUp(self):
        test_checkout.CheckoutTests.setUp(self)
        self.order=checkout.place(*self.intent(self.rate()))
        self.pk=self.order.attempt.pk

    def test_unknown_mismatch_and_failure(self):
        self.assertEqual(check(self.pk),"unknown")
        simulate(self.pk,"mismatch")
        self.assertEqual(check(self.pk),"mismatch")
        self.assertEqual(checkout.reserved_count(self.policy),1)
        simulate(self.pk,"failed")
        self.assertEqual(check(self.pk),"failed")
        self.assertEqual(checkout.reserved_count(self.policy),0)
        simulate(self.pk,"success")
        self.assertEqual(check(self.pk),"conflict")
        self.assertFalse(Ticket.objects.exists())

    def test_atomic_retry(self):
        simulate(self.pk,"success")
        with patch("apps.billing.checkout.issue",side_effect=RuntimeError),self.assertRaises(RuntimeError):
            check(self.pk)
        self.assertFalse(PaymentCheck.objects.exists())
        self.assertEqual(checkout.reserved_count(self.policy),1)
        self.assertEqual(check(self.pk),"success")
        self.assertEqual(check(self.pk),"success")
        self.assertEqual(Ticket.objects.count(),1)
        self.assertEqual(DeliveryIntent.objects.count(),1)

    def test_stale(self):
        self.policy.generation+=1
        self.policy.save()
        simulate(self.pk,"success")
        self.assertEqual(check(self.pk),"review")
        self.assertFalse(Ticket.objects.exists())

    def test_view(self):
        url=f"/staff/payments/{self.meeting.public_id}/"
        self.assertEqual(self.client.get(url,secure=True).status_code,403)
        PermissionGrant.objects.create(staff=self.staff,capability="finance.view",scope_type="event",
            event=self.meeting.event,valid_from=self.now)
        page=self.client.get(url,secure=True)
        self.assertContains(page,str(self.pk))
        self.assertNotContains(page,"guest@example.invalid")
        self.assertNotContains(self.client.get(url+"?state=failed",secure=True),str(self.pk))

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_duplicate(self):
        simulate(self.pk,"success")
        signal=uuid4()
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return check(self.pk,signal)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(run,range(2))),["success"]*2)
        self.assertEqual(PaymentCheck.objects.count(),1)
        self.assertEqual(Ticket.objects.count(),1)
