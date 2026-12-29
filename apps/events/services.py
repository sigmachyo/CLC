from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from .resolver import upcoming_virtual, order
from .models import Event, EventOccurrence
def public_occurrences():
    return EventOccurrence.objects.filter(event__status=Event.Status.PUBLISHED).select_related(
        "event","event__cover","event__default_location","event__category","location_override"
    )
def upcoming(now=None):
    now = now or timezone.now()
    return public_occurrences().filter(schedule_state=EventOccurrence.State.SCHEDULED,
        effective_end_at__gt=now).order_by("effective_start_at","pk")
def next_service(now=None):
    now = now or timezone.now()
    stored = upcoming(now).filter(event__is_main_service=True, effective_start_at__gte=now).first()
    computed = upcoming_virtual(now, include_running=False, event__is_main_service=True)
    return min(([stored] if stored else []) + computed, key=order, default=None)
def home_events(now=None):
    now = now or timezone.now()
    rows = upcoming(now).filter(event__show_on_home=True, event__is_main_service=False, effective_start_at__gte=now)
    from django.db.models import OuterRef, Subquery
    earliest = rows.filter(event_id=OuterRef("event_id")).values("pk")[:1]
    stored = list(rows.filter(pk=Subquery(earliest))[:3])
    computed = upcoming_virtual(now, include_running=False, event__show_on_home=True, event__is_main_service=False)
    result = {}
    for meeting in sorted(stored + computed, key=order):
        result.setdefault(meeting.event_id, meeting)
    return list(result.values())[:3]
@transaction.atomic
def create_one_off(*, slug, title, starts_at, ends_at, **fields):
    if timezone.is_naive(starts_at) or timezone.is_naive(ends_at) or ends_at <= starts_at:
        raise ValidationError("Нужен корректный интервал времени с часовым поясом.")
    event = Event(slug=slug,title=title,kind=Event.Kind.ONE_OFF,**fields)
    event.full_clean()
    event.save()
    occurrence = EventOccurrence(event=event,effective_start_at=starts_at,effective_end_at=ends_at)
    occurrence.full_clean()
    occurrence.save()
    return occurrence
@transaction.atomic
def reschedule(*, occurrence_id, expected_revision, starts_at, ends_at):
    item = EventOccurrence.objects.select_for_update().get(public_id=occurrence_id)
    if item.revision != expected_revision or item.schedule_state == EventOccurrence.State.CANCELLED:
        raise ValidationError("Состояние встречи изменилось; обновите данные.")
    if timezone.is_naive(starts_at) or timezone.is_naive(ends_at) or ends_at <= starts_at:
        raise ValidationError("Некорректное время.")
    item.effective_start_at, item.effective_end_at = starts_at, ends_at
    item.schedule_state = EventOccurrence.State.SCHEDULED
    item.rescheduled_at = timezone.now()
    item.revision += 1
    item.full_clean()
    item.save()
    return item
