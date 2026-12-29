"""Read-only, local-calendar projection. Persist a slot only for a durable reference."""
from datetime import date, datetime, timedelta
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Event, EventOccurrence, RecurrenceRule
from .recurrence import CHURCH_TZ


def order(row):
    return (row.effective_start_at, row.pk or 0, row.event_id, str(row.slot_key))


def slot_dates(rule, slot, start, end):
    """Jump directly to the first matching week. End is exclusive."""
    first = max(start, rule.effective_from, rule.anchor_date)
    stop = min(end, rule.effective_to or end)
    if first >= stop:
        return
    anchor = rule.anchor_date - timedelta(days=rule.anchor_date.weekday())
    step = 7 * rule.interval_weeks
    base = anchor + timedelta(days=slot.weekday - 1)
    current = base + timedelta(days=max(0, ((first-base).days + step - 1) // step) * step)
    while current < stop:
        yield current
        if (stop-current).days <= step:
            return
        current += timedelta(days=step)


def virtual(start, end, *, filters=None, first_only=False, threshold=None, running=False):
    """Overlay every concrete nominal key, including cancellations and moves outside this window."""
    if not 0 < (end-start).days <= (540 if first_only else 90):
        raise ValidationError("Недопустимый диапазон расписания.")
    rules = list(RecurrenceRule.objects.filter(
        event__kind="recurring", event__status="published", effective_from__lt=end, **(filters or {})
    ).filter(Q(effective_to=None) | Q(effective_to__gt=start)).select_related(
        "event__cover","event__default_location", "event__category").prefetch_related("slots"))
    if not rules:
        return []
    occupied = set(EventOccurrence.objects.filter(
        event_id__in={r.event_id for r in rules}, nominal_local_date__gte=start, nominal_local_date__lt=end
    ).values_list("event_id", "slot_key", "nominal_local_date"))
    rows = []
    for rule in rules:
        for slot in rule.slots.all():
            for day in slot_dates(rule, slot, start, end):
                if (rule.event_id, slot.slot_key, day) in occupied:
                    continue
                begin = datetime.combine(day, slot.local_start_time, tzinfo=CHURCH_TZ)
                row = EventOccurrence(event=rule.event, nominal_local_date=day, slot_key=slot.slot_key,
                    effective_start_at=begin, effective_end_at=begin+timedelta(seconds=slot.duration_seconds))
                if threshold and (row.effective_end_at <= threshold if running else begin < threshold):
                    continue
                rows.append(row)
                if first_only:
                    break
    return sorted(rows, key=order)


def upcoming_virtual(now=None, *, include_running=True, **filters):
    now = now or timezone.now()
    today = timezone.localdate(now)
    start = today - timedelta(days=7) if include_running else today
    return virtual(start, today + timedelta(days=460), filters=filters, first_only=True,
                   threshold=now, running=include_running)


def resolve(event, slot, day):
    try:
        slot = UUID(str(slot))
        day = date.fromisoformat(str(day))
        if not 1900 <= day.year <= 9997:
            return None
    except (ValueError, TypeError):
        return None
    existing = event.occurrences.filter(slot_key=slot, nominal_local_date=day).first()
    if existing:
        return existing
    return next((r for r in virtual(day, day + timedelta(days=1), filters={"event_id": event.pk})
                 if r.slot_key == slot), None)


@transaction.atomic
def pin(event_id, slot, day):
    event = Event.objects.select_for_update().filter(pk=event_id, status="published").first()
    if not event:
        raise ValidationError("Мероприятие недоступно.")
    row = resolve(event, slot, day)
    if not row or row.schedule_state != "scheduled" or row.effective_end_at <= timezone.now():
        raise ValidationError("Дата больше недоступна.")
    if not row.pk:
        row.save()
    return row
