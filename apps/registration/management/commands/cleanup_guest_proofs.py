from django.core.management.base import BaseCommand
from apps.registration.maintenance import cleanup


class Command(BaseCommand):
    help = "Clean a bounded batch of expired local guest email proofs."

    def handle(self,*args,**options):
        self.stdout.write(f"removed={cleanup()}")
