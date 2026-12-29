"""Read-only integrity checks for a bounded page of the local editorial registry."""
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.verification import _require_sandbox
from apps.content.covers import readable
from apps.content.models import EditorialImage


class Command(BaseCommand):
    help = "Check one page of eligible cover files. Resume with --after using the returned cursor."

    def add_arguments(self, parser):
        parser.add_argument("--after", type=int, default=0)
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        _require_sandbox()
        after, limit = options["after"], options["limit"]
        if not (0 <= after < 2**63 and 1 <= limit <= 100):
            raise CommandError("Проверьте курсор и размер страницы от 1 до 100.")
        rows = list(EditorialImage.objects.filter(pk__gt=after).only(
            "file_key", "size", "digest", "rights_until", "withdrawn_at").order_by("pk")[:limit+1])
        invalid = []
        skipped = checked = 0
        for image in rows[:limit]:
            if not image.available:
                skipped += 1
            elif readable(image):
                checked += 1
            elif image.available:
                invalid.append(image.pk)
            else:
                skipped += 1
        cursor = rows[limit-1].pk if len(rows) > limit else "end"
        self.stdout.write(f"verified={checked} skipped={skipped} invalid={len(invalid)} after={cursor}")
        if invalid:
            raise CommandError("Недоступны ресурсы № " + ", ".join(map(str, invalid)))
