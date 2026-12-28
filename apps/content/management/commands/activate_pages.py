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
        from apps.content.notices import activate_notice
        from apps.content.models import AnnouncementRevision
        notices = list(AnnouncementRevision.objects.filter(phase="scheduled", show_from__lte=timezone.now())
                       .order_by("show_from", "pk").values_list("pk", flat=True)[:50])
        self.stdout.write(f"Activated {sum(activate_notice(pk) for pk in notices)} of {len(notices)} notices")
        from apps.events.editorial import activate as activate_event
        from apps.events.models import EventRevision
        events = list(EventRevision.objects.filter(phase="scheduled", due__lte=timezone.now())
                      .order_by("due", "pk").values_list("pk", flat=True)[:50])
        self.stdout.write(f"Activated {sum(activate_event(pk) for pk in events)} events out of {len(events)}")
