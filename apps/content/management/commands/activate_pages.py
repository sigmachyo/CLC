from django.core.management.base import BaseCommand
from django.utils import timezone
from apps.content.editorial import activate
from apps.content.models import PageSchedule


class Command(BaseCommand):
    help = "Check due sandbox page publications and revalidate the original grant."

    def handle(self, *args, **options):
        ids = list(PageSchedule.objects.filter(due__lte=timezone.now()).order_by("due")
                   .values_list("pk", flat=True)[:50])
        self.stdout.write(f"Activated {sum(activate(pk) for pk in ids)} of {len(ids)} candidates")
