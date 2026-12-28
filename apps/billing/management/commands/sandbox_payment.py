from uuid import UUID

from django.core.management.base import BaseCommand,CommandError

from apps.billing.models import Attempt
from apps.billing.settlement import check


class Command(BaseCommand):
    help="Local payment simulator and reconciliation. No network."

    def add_arguments(self,parser):
        parser.add_argument("attempt",type=UUID)
        parser.add_argument("--simulate",choices=["pending","unknown","success","failed","mismatch"])

    def handle(self,attempt,simulate=None,**options):
        try:
            if simulate:
                from apps.billing import settlement
                settlement.simulate(attempt,simulate)
            return check(attempt)
        except Attempt.DoesNotExist:
            raise CommandError("Попытка не найдена.")
