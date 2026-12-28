from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from apps.events.services import upcoming, next_service, home_events
from .models import Page, PageRevision, Announcement
def active_announcements(now=None):
    now = now or timezone.now()
    eligible_event = upcoming(now).filter(event_id=OuterRef("event_id"))
    return Announcement.objects.filter(status=Announcement.Status.PUBLISHED,show_from__lte=now,
        show_until__gt=now).annotate(has_eligible_event=Exists(eligible_event)).filter(
        Q(kind=Announcement.Kind.INFORMATION)|Q(kind=Announcement.Kind.EVENT,has_eligible_event=True)
    ).select_related("event").order_by("-featured","position","pk")
def homepage_data(now=None):
    now = now or timezone.now()
    service = next_service(now)
    events = home_events(now)
    all_active = active_announcements(now)
    # M07 not wired: never infer a live broadcast from the schedule.
    hero_announcement = all_active.filter(featured=True).first()
    hero_event = None if hero_announcement else (events[0] if events else None)
    if hero_announcement:
        all_active = all_active.exclude(pk=hero_announcement.pk)
    return {"service": service,"events": events,"hero_announcement":hero_announcement,
            "hero_event":hero_event,"announcements":list(all_active[:6])}
@transaction.atomic
def publish_revision(page_id, revision_id):
    page = Page.objects.select_for_update().get(pk=page_id)
    revision = PageRevision.objects.select_for_update().get(pk=revision_id,page_id=page_id)
    if revision.published_at:
        raise ValidationError("Опубликованную версию нельзя перепубликовать напрямую.")
    if not revision.title.strip() or not revision.body.strip():
        raise ValidationError("Заполните заголовок и текст.")
    revision.published_at = timezone.now()
    revision.save(update_fields=["published_at"])
    page.published_revision = revision
    page.save(update_fields=["published_revision"])
