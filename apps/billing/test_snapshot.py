from io import StringIO
from unittest import skipUnless

from django.core.management import call_command,CommandError
from django.db import connection
from django.test import TransactionTestCase,override_settings

from apps.accounts.tests import SANDBOX
from . import test_settlement,settlement
from .management.commands.check_sandbox_ledger import inspect_snapshot
from .models import Order


@skipUnless(connection.vendor in ("postgresql", "mysql"), "read only snapshot")
@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class SnapshotTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent
    setUp=test_settlement.SettlementTests.setUp

    def test_detection_without_repair(self):
        self.assertFalse(any(inspect_snapshot()["violations"].values()))
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)
        report=inspect_snapshot()
        self.assertEqual(report["issued"],1)
        self.assertEqual(report["gross_kopecks"],10005)
        self.assertFalse(any(report["violations"].values()))
        Order.objects.filter(pk=self.order.pk).update(amount=1)
        output=StringIO()
        with self.assertRaises(CommandError):
            call_command("check_sandbox_ledger",stdout=output)
        self.assertIn('"order_totals": 1',output.getvalue())
        self.assertNotIn(str(self.order.pk),output.getvalue())
        self.order.refresh_from_db()
        self.assertEqual(self.order.amount,1)
