"""Ephemeral loopback TLS exercise, no remote server or credentials."""
import http.client
import json
import secrets
import ssl
from urllib.parse import urlsplit
from uuid import uuid4

from django.test import TransactionTestCase,override_settings
from apps.accounts.tests import SANDBOX
from apps.billing import settlement,test_settlement
from apps.billing.models import PaymentSignal
from apps.core.jobs import claim_job,execute_claim
from apps.registration.models import Ticket
from scripts.staff_browser import local_https


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class LocalSignalTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent
    setUp=test_settlement.SettlementTests.setUp

    def test_delivery(self):
        token=secrets.token_urlsafe(40)
        body=json.dumps(dict(event_id=str(uuid4()),event="payment.succeeded",
                             external_id=str(self.order.attempt.external_id)))
        with override_settings(SANDBOX_SIGNAL_TOKEN=token),local_https(with_ca=True) as (origin,certificate):
            port=urlsplit(origin).port
            context=ssl.create_default_context(cadata=certificate)
            for _ in range(2):
                conn=http.client.HTTPSConnection("localhost",port,context=context,timeout=5)
                try:
                    conn.request("POST","/sandbox/payments/signal/",body=body,
                        headers={"Content-Type":"application/json","Authorization":"Bearer "+token})
                    result=conn.getresponse()
                    self.assertEqual(result.status,200)
                    self.assertEqual(result.read(),b"")
                finally:
                    conn.close()
        self.assertEqual(PaymentSignal.objects.count(),1)
        self.assertFalse(Ticket.objects.exists())
        settlement.simulate(self.pk,"success")
        self.assertTrue(execute_claim(claim_job()))
        self.assertEqual(Ticket.objects.count(),1)
