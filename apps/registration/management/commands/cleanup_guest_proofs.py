from django.core.management.base import BaseCommand
from django.utils import timezone
from apps.registration.models import GuestProof
from apps.registration.services import guard


class Command(BaseCommand):
    help = "Clean a bounded batch of expired local guest email proofs."

    def handle(self,*args,**options):
        guard()
        now=timezone.now()
        expired=GuestProof.objects.filter(expires_at__lte=now)
        keys=list(expired.order_by("expires_at","pk").values_list("pk",flat=True)[:200])
        removed,_=expired.filter(pk__in=keys).delete()
        self.stdout.write(f"removed={removed}")
