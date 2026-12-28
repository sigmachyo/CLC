from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.core import mail
from django.db import connection,close_old_connections
from django.test import Client,TransactionTestCase,override_settings
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.registration import recovery
from apps.registration.models import BookingAccess,Recovery
from . import settlement,test_settlement
from .models import OrderAccess


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class OrderRecoveryTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent
    setUp=test_settlement.SettlementTests.setUp

    def find(self,client,email="guest@example.invalid",number=None):
        response=client.post("/tickets/",dict(email=email,operation=number or ""),secure=True)
        self.assertEqual(response.status_code,302)
        code=mail.outbox[-1].body.split()[-1]
        self.assertEqual(client.post(response.url,dict(code=code),secure=True).status_code,302)
        return client.get(response.url,secure=True)

    def test_follow_through_and_expire(self):
        client=Client()
        path=f"/orders/{self.order.pk}/"
        self.assertEqual(client.get(path,secure=True).status_code,404)
        self.assertContains(self.find(client,number=self.order.pk),path)
        self.assertContains(client.get(path,secure=True),"Ожидается результат")
        self.assertEqual(Client().get(path,secure=True).status_code,404)
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)
        self.order.refresh_from_db()
        receipt=f"/join/receipt/{self.order.booking_id}/"
        self.assertContains(client.get(path,secure=True),receipt)
        self.assertContains(client.get(receipt,secure=True),"Запись подтверждена")
        self.assertContains(self.find(Client(),number=self.order.pk),receipt)
        Recovery.objects.update(expires_at=timezone.now()-timedelta(seconds=1))
        for url in (path,receipt):
            self.assertEqual(client.get(url,secure=True).status_code,404)

    def test_filter(self):
        self.assertNotContains(self.find(Client(),number=uuid4()),str(self.order.pk))
        self.assertNotContains(self.find(Client(),"other@example.invalid"),str(self.order.pk))
        self.assertFalse(OrderAccess.objects.exists())
        settlement.check(self.pk)
        self.assertContains(self.find(Client()),"Платёж проверяется")
        self.assertEqual(OrderAccess.objects.count(),1)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_race(self):
        settlement.simulate(self.pk,"success")
        browser=uuid4()
        challenge=recovery.start(browser,"guest@example.invalid",self.order.pk)
        code=mail.outbox[-1].body.split()[-1]
        barrier=Barrier(2)
        def run(pay):
            try:
                barrier.wait(timeout=5)
                if pay:
                    return settlement.check(self.pk)
                return recovery.verify(challenge,browser,code)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(run,[True,False])),["success",True])
        self.assertEqual(BookingAccess.objects.count(),1)
        self.assertEqual(recovery.owned(browser).count(),1)
