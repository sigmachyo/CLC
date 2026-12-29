from django.core.management.base import BaseCommand
from django.db.models import Exists,OuterRef

from apps.billing.inbox import rematch
from apps.billing.models import Attempt,PaymentSignal
from apps.billing.pricing import guard


class Command(BaseCommand):
    help="Recheck up to 50 previously unmatched local simulator signals."

    def handle(self,**options):
        guard()
        known=Attempt.objects.filter(external_id=OuterRef("external_id"))
        keys=list(PaymentSignal.objects.filter(Exists(known),unmatched=True)
                  .order_by("received_at","pk").values_list("pk",flat=True)[:50])
        self.stdout.write(f"matched={sum(rematch(key) for key in keys)}")
