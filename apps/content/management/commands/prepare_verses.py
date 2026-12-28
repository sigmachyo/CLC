from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from apps.content import verses, verse_images
from apps.content.models import VerseDay


class Command(BaseCommand):
    help = "Reconcile local daily assignments and render missing private exports."

    def handle(self, *args, **options):
        created = verses.plan()
        today = timezone.localdate()
        rendered = failures = 0
        rows = VerseDay.objects.filter(day__range=(today,today+timedelta(days=verses.DAYS)),
            verse__state="approved",verse__valid_from__lte=today+timedelta(days=verses.DAYS)
            ).select_related("verse").order_by("day")
        for item in rows:
            if item.verse.valid_until and item.verse.valid_until<item.day:
                continue
            try:
                rendered += int(verse_images.prepare(item))
            except (ValueError,OSError):
                failures += 1
        verse_images.cleanup()
        self.stdout.write(f"assignments={created} images={rendered} render_failures={failures}")
