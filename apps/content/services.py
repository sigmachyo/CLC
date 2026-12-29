from django.db.models import F, Exists, OuterRef, Q
from django.utils import timezone
from apps.events.services import upcoming, next_service, home_events
from .models import Announcement
def active_announcements(now=None):
    now = now or timezone.now()
    eligible_event = upcoming(now).filter(event_id=OuterRef("event_id"))
    return (Announcement.objects.filter(status="published", show_from__lte=now)
            .filter(Q(show_until__gt=now) | Q(show_until=None, occurrence__isnull=False))
            .filter(Q(kind="information") | (Q(kind="event", occurrence=None) & Exists(eligible_event))
                    | Q(kind="event", occurrence__event_id=F("event_id"), event__status="published",
                        occurrence__schedule_state="scheduled", occurrence__effective_end_at__gt=now))
            .select_related("cover", "event", "event__cover", "occurrence__event__default_location", "occurrence__location_override")
            .order_by("-featured", "position", "pk"))


def homepage_data(now=None, *, offset=0):
    now = now or timezone.now()
    service = next_service(now)
    events = home_events(now)
    all_active = active_announcements(now)
    from apps.library.live import snapshot
    live=snapshot(now)
    if live:
        hero_announcement=None
        notices=list(all_active[offset:offset+7])
    elif offset:
        hero_announcement = all_active.filter(featured=True).first()
        if hero_announcement:
            all_active = all_active.exclude(pk=hero_announcement.pk)
        notices = list(all_active[offset:offset+7])
    else:
        notices = list(all_active[:8])
        hero_announcement = notices.pop(0) if notices and notices[0].featured else None
    hero_event = None if live or hero_announcement else (events[0] if events else None)
    return {"live":live, "next_offset": offset + 6 if len(notices) > 6 else None,
            "previous_offset": max(0, offset - 6) if offset else None,
            "service": service,"events": events,"hero_announcement":hero_announcement,
            "hero_event":hero_event,"announcements":notices[:6]}
