from uuid import UUID

from django.core.management.base import BaseCommand,CommandError
from django.utils import timezone

from apps.billing.models import Attempt,SandboxStatement
from apps.billing.pricing import guard


class Command(BaseCommand):
    help="Generate an isolated fixture for reconciliation. No network."

    def add_arguments(self,parser):
        parser.add_argument("attempt",type=UUID)
        parser.add_argument("kopecks",type=int)

    def handle(self,attempt,kopecks,**options):
        guard()
        item=Attempt.objects.filter(pk=attempt,receipt__isnull=False).first()
        if not item or not 0<kopecks<2**63:
            raise CommandError("Проверьте поступление и сумму.")
        return str(SandboxStatement.objects.create(external_id=item.external_id,amount=kopecks,
            occurred_at=timezone.now()).pk)
