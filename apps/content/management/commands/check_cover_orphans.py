from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from apps.accounts.verification import _require_sandbox
from apps.content.storage import orphans


class Command(BaseCommand):
    help = "Check old untracked cover files in the local sandbox."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        _require_sandbox()
        try:
            count = orphans(options["apply"])
        except (ValidationError, OSError) as exc:
            raise CommandError("Хранилище недоступно для проверки.") from exc
        self.stdout.write(("removed=" if options["apply"] else "candidates=") + str(count))
