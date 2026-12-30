"""Read-only invariants for the isolated migration rehearsal."""
import json

from django.core.management.base import BaseCommand,CommandError
from django.db import connection,transaction
from django.db.models import Count,F,Q,Sum

from apps.billing.models import Order,ReceiptFact,ExternalCorrection,OrderLine,Attempt
from apps.billing.pricing import guard
from apps.billing.ledger import total


@transaction.atomic
def inspect_snapshot():
    guard()
    if connection.vendor not in ("postgresql", "mysql"):
        raise CommandError("PostgreSQL or MySQL required")
    with connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    orders=Order.objects.annotate(line_sum=Sum("lines__total"),size=Count("lines"))
    receipts=ReceiptFact.objects.annotate(adjusted=Sum("externalcorrection__amount",
        filter=Q(externalcorrection__accepted=True),default=0))
    confirmed=OrderLine.objects.filter(order__state="confirmed")
    violations={
        "order_totals":orders.filter(Q(size=0)|~Q(amount=F("line_sum"))).count(),
        "attempt_amount":Attempt.objects.exclude(amount=F("order__amount")).count(),
        "receipt_amount":receipts.exclude(amount=F("attempt__amount")).count(),
        "excess_adjustment":receipts.filter(adjusted__gt=F("amount")).count(),
        "missing_receipt":Attempt.objects.filter(state="success",receipt=None).count(),
        "unpaid":Order.objects.filter(state="confirmed",amount__gt=0).exclude(attempt__state="success").count(),
        "fulfillment":confirmed.filter(Q(registration=None)|Q(registration__ticket=None)|
            ~Q(registration__booking=F("order__booking"))|~Q(registration__position=F("position"))).count(),
        "premature":OrderLine.objects.exclude(order__state="confirmed").filter(registration__isnull=False).count(),
    }
    return dict(orders=orders.count(),positions=OrderLine.objects.count(),issued=confirmed.count(),
        gross_kopecks=total(ReceiptFact.objects.all()),
        corrections_kopecks=total(ExternalCorrection.objects.filter(accepted=True)),violations=violations)


class Command(BaseCommand):
    help="Inspect local financial invariants without exporting identifiers."

    def handle(self,**options):
        report=inspect_snapshot()
        self.stdout.write(json.dumps(report,sort_keys=True))
        if any(report["violations"].values()):
            raise CommandError("Нарушена целостность тестового среза.")
