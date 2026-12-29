from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.db import connection,close_old_connections
from django.test import TransactionTestCase,override_settings
from django.utils import timezone
from apps.accounts.models import PermissionGrant
from apps.accounts.tests import SANDBOX
from . import test_ledger,ledger,settlement,report
from .models import PaymentRead,Order


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class ReportTests(TransactionTestCase):
    rate=test_ledger.LedgerTests.rate
    intent=test_ledger.LedgerTests.intent
    document=test_ledger.LedgerTests.document

    def setUp(self):
        test_ledger.LedgerTests.setUp(self)
        self.url=f"/staff/payments/{self.meeting.public_id}/?state=attention"
        self.grant=PermissionGrant.objects.create(staff=self.staff,capability="finance.view",
            scope_type="event",event=self.meeting.event,valid_from=self.now)

    def test_mismatch_and_resolution(self):
        self.assertNotContains(self.client.get(self.url,secure=True),str(self.pk))
        settlement.simulate(self.pk,"mismatch")
        settlement.check(self.pk)
        response=self.client.get(self.url,secure=True)
        self.assertContains(response,"Не совпали данные операции")
        self.assertNotContains(response,"guest@example.invalid")
        self.assertNotContains(response,str(self.order.attempt.external_id))
        self.assertEqual(PaymentRead.objects.filter(selection="attention",shown=1).count(),1)
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)
        self.assertNotContains(self.client.get(self.url,secure=True),str(self.pk))
        test_ledger.LedgerTests.grant(self)
        ledger.reconcile(self.key,self.policy,self.document(self.order.amount+1))
        self.assertContains(self.client.get(self.url,secure=True),"непринятая внешняя корректировка")

    def test_late_payment_after_failure(self):
        settlement.simulate(self.pk,"failed")
        settlement.check(self.pk)
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)
        response=self.client.get(self.url,secure=True)
        self.assertContains(response,"противоречие")
        self.assertContains(response,"билеты не выданы")
        self.order.refresh_from_db()
        self.assertEqual(self.order.state,"failed")

    def test_overdue_and_revoke(self):
        Order.objects.filter(pk=self.order.pk).update(review_at=timezone.now())
        self.assertContains(self.client.get(self.url,secure=True),"Срок ожидания истёк")
        self.grant.revoked_at=timezone.now()
        self.grant.save()
        self.assertEqual(self.client.get(self.url,secure=True).status_code,403)
        self.assertEqual(PaymentRead.objects.count(),1)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_snapshot_during_settlement(self):
        settlement.simulate(self.pk,"success")
        barrier=Barrier(2)
        def run(read):
            try:
                barrier.wait(timeout=5)
                if read:
                    snap=report.report(self.policy,self.key,"",1)
                    return snap["page"][0].state,snap["totals"]["number"]
                return settlement.check(self.pk)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            result,state=pool.map(run,[True,False])
        self.assertEqual(state,"success")
        self.assertIn(result,[("pending",0),("confirmed",1)])

    def test_index_only_shows_warning_with_view_grant(self):
        settlement.simulate(self.pk,"mismatch")
        settlement.check(self.pk)
        path="/staff/payments/"
        self.assertContains(self.client.get(path,secure=True),self.url)
        test_ledger.LedgerTests.grant(self)
        self.grant.revoked_at=timezone.now()
        self.grant.save()
        self.assertNotContains(self.client.get(path,secure=True),self.url)
        self.assertFalse(PaymentRead.objects.exists())

    def test_scoped_recheck_never_accepts_posted_status(self):
        from uuid import uuid4
        from django.test import Client
        from django.urls import reverse
        from .models import PaymentCheck
        from apps.registration.models import Ticket
        route=reverse("payment_recheck",args=[self.meeting.public_id,self.pk])
        self.assertEqual(self.client.get(route,secure=True).status_code,405)
        self.assertEqual(self.client.post(route,secure=True).status_code,403)
        test_ledger.LedgerTests.grant(self)
        self.assertEqual(Client(enforce_csrf_checks=True).post(route,secure=True).status_code,403)
        self.assertEqual(self.client.post(reverse("payment_recheck",args=[uuid4(),self.pk]),secure=True).status_code,403)
        self.assertEqual(self.client.post(route,secure=True).status_code,409)
        self.assertFalse(PaymentCheck.objects.exists())
        Order.objects.filter(pk=self.order.pk).update(review_at=timezone.now())
        self.assertContains(self.client.get(self.url,secure=True),route)
        result=self.client.post(route,{"status":"success","amount":"0"},secure=True)
        self.assertContains(result,"Статус неизвестен")
        self.assertEqual(PaymentCheck.objects.get().requested_by,self.staff.account.public_id)
        self.assertFalse(Ticket.objects.exists())
        self.assertEqual(self.client.post(route,secure=True).status_code,409)
        self.assertNotContains(self.client.get(self.url,secure=True),route)
        self.assertEqual(PaymentCheck.objects.count(),1)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_two_rechecks_one_ticket(self):
        from django.core.exceptions import ValidationError
        from .models import PaymentCheck,ReceiptFact
        from apps.registration.models import Ticket
        test_ledger.LedgerTests.grant(self)
        Order.objects.filter(pk=self.order.pk).update(review_at=timezone.now())
        settlement.simulate(self.pk,"success")
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return settlement.recheck(self.key,self.meeting.public_id,self.pk)
            except ValidationError:
                return "stale"
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(run,range(2)),["success","stale"])
        for model in (PaymentCheck,ReceiptFact,Ticket):
            self.assertEqual(model.objects.count(),1)
