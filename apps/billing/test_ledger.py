from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

from django.db import connection,close_old_connections
from django.test import TransactionTestCase,override_settings
from django.utils import timezone

from apps.accounts.models import PermissionGrant
from apps.accounts.tests import SANDBOX
from apps.registration.models import Ticket
from . import test_settlement,ledger,settlement
from .models import ReceiptFact,SandboxStatement,ExternalCorrection


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class LedgerTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent
    setUp=test_settlement.SettlementTests.setUp

    def grant(self):
        PermissionGrant.objects.create(staff=self.staff,capability="finance.reconcile",scope_type="event",
            event=self.meeting.event,valid_from=self.now)

    def document(self,amount):
        return SandboxStatement.objects.create(external_id=self.order.attempt.external_id,
            amount=amount,occurred_at=timezone.now()).pk

    def test_partial(self):
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)
        doc=self.document(2000)
        url=f"/staff/payments/{self.meeting.public_id}/reconcile/"
        self.assertEqual(self.client.post(url,{"document":doc},secure=True).status_code,403)
        self.grant()
        for _ in range(2):
            self.assertContains(self.client.post(url,{"document":doc},secure=True),"Документ учтён")
        self.assertEqual(ExternalCorrection.objects.count(),1)
        self.assertEqual(ledger.summary(self.policy)["net"],"80,05 ₽")
        self.assertIsNone(Ticket.objects.get().revoked_at)

    def test_late(self):
        settlement.simulate(self.pk,"failed")
        settlement.check(self.pk)
        settlement.simulate(self.pk,"success")
        for _ in range(2):
            self.assertEqual(settlement.check(self.pk),"conflict")
        self.assertEqual(ReceiptFact.objects.count(),1)
        report=ledger.summary(self.policy)
        self.assertEqual(report["gross"],"100,05 ₽")
        self.assertEqual(report["number"],0)
        self.assertFalse(Ticket.objects.exists())

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_over_limit(self):
        self.grant()
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)
        barrier=Barrier(2)
        def run(doc):
            try:
                barrier.wait(timeout=5)
                return ledger.reconcile(self.key,self.policy,doc).accepted
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,[self.document(7000),self.document(7000)])),1)
        self.assertEqual(ledger.summary(self.policy)["exceptions"],1)
