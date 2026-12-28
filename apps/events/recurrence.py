"""Bounded recurring-event materialization; no database writes on public reads.
A revision closes the previous effective period, keeps stable slot keys, and
reconciles only already materialized unaffected future rows. No ticketing yet:
once ticketing is introduced, changes must use its explicit impact workflow.
"""
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from uuid import UUID,uuid4
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max,Q
from django.utils import timezone
from .models import Event,EventOccurrence,RecurrenceRule,RecurrenceSlot

CHURCH_TZ=ZoneInfo("Asia/Krasnoyarsk")
MAX_WINDOW_DAYS=90

def local_today():
    return timezone.now().astimezone(CHURCH_TZ).date()

def _validate_slot(data):
    slot=RecurrenceSlot(slot_key=data.get("slot_key") or uuid4(),weekday=data["weekday"],
        local_start_time=data["local_start_time"],duration_seconds=data["duration_seconds"])
    if not isinstance(slot.slot_key,UUID):
        raise ValidationError("Invalid recurrence slot key.")
    # Validate actual field constraints except rule FK (not assigned yet).
    slot.clean_fields(exclude=["rule"])
    if not (1<=slot.weekday<=7 and 1<=slot.duration_seconds<=604800):
        raise ValidationError("Invalid weekday or duration.")
    if slot.local_start_time.tzinfo is not None:
        raise ValidationError("Use a local wall-clock time.")
    return slot

def _expected(rule,slots,start,end):
    if not 0 < (end-start).days <= MAX_WINDOW_DAYS:
        raise ValidationError("Recurrence window must be 1..90 days.")
    date=max(start,rule.effective_from)
    stop=min(end,rule.effective_to) if rule.effective_to else end
    anchor=rule.anchor_date-timedelta(days=rule.anchor_date.weekday())
    result={}
    while date<stop:
        week=(date-timedelta(days=date.weekday())-anchor).days//7
        if week>=0 and week%rule.interval_weeks==0:
            for slot in slots:
                if date.isoweekday()==slot.weekday:
                    starts=datetime.combine(date,slot.local_start_time,tzinfo=CHURCH_TZ)
                    result[(slot.slot_key,date)]=(starts,starts+timedelta(seconds=slot.duration_seconds))
        date+=timedelta(days=1)
    return result

@transaction.atomic
def publish_rule(*,event_id,effective_from,anchor_date,interval_weeks,slots,effective_to=None,keep_existing=False):
    """Serialize revisions on Event; reject past and overlapping future changes.
    This is a domain operation for the future authorized CMS, not an exposed API.
    """
    event=Event.objects.select_for_update().get(pk=event_id)
    if event.kind!=Event.Kind.RECURRING:
        raise ValidationError("Regularity is only for recurring events.")
    today=local_today()
    if effective_from<today or anchor_date>effective_from:
        raise ValidationError("Rule must start today or later and anchor no later than its start.")
    if not 1<=interval_weeks<=52 or not 1<=len(slots)<=14 or (effective_from-today).days>MAX_WINDOW_DAYS:
        raise ValidationError("Unsupported schedule range or number of slots.")
    previous=RecurrenceRule.objects.filter(event=event).order_by("-effective_from").first()
    if effective_to is not None and effective_to <= effective_from:
        raise ValidationError("Дата окончания должна быть не раньше начала.")
    if previous and previous.effective_from>=effective_from:
        raise ValidationError("Only a new forward revision of the latest open schedule is supported.")
    items=[_validate_slot(slot) for slot in slots]
    if len({s.slot_key for s in items})!=len(items) or len({(s.weekday,s.local_start_time) for s in items})!=len(items):
        raise ValidationError("Duplicate schedule slot.")
    # Slots kept by the editor must reference the immediately prior rule's stable keys.
    previous_keys=set(previous.slots.values_list("slot_key",flat=True)) if previous else set()
    for data,item in zip(slots,items):
        if data.get("slot_key") and item.slot_key not in previous_keys:
            raise ValidationError("Unknown previous schedule slot.")
    version=(RecurrenceRule.objects.filter(event=event).aggregate(v=Max("version"))["v"] or 0)+1
    if previous and (previous.effective_to is None or previous.effective_to > effective_from):
        previous.effective_to=effective_from
        previous.save(update_fields=["effective_to"])
    rule=RecurrenceRule.objects.create(event=event,version=version,effective_from=effective_from,
        anchor_date=anchor_date,interval_weeks=interval_weeks,effective_to=effective_to)
    for slot in items:
        slot.rule=rule
        slot.full_clean()
    RecurrenceSlot.objects.bulk_create(items)
    # Update already materialized rows from cutoff to bounded horizon.
    # Preserve moved/explicitly cancelled occurrences; retired slots are cancelled, not deleted.
    end=effective_from+timedelta(days=MAX_WINDOW_DAYS)
    existing=list(EventOccurrence.objects.select_for_update().filter(event=event,
        nominal_local_date__gte=effective_from,nominal_local_date__lt=end).order_by("pk"))
    expected=_expected(rule,items,effective_from,end)
    if EventOccurrence.objects.filter(event=event,nominal_local_date__gte=end).exists():
        # Do not silently leave out-of-horizon existing commitments with old dates.
        raise ValidationError("Future materialized rows beyond supported revision horizon.")
    for row in existing:
        if row.effective_start_at and row.effective_start_at <= timezone.now():
            continue
        if keep_existing and row.schedule_state == "scheduled" and not row.rescheduled_at:
            row.preserved = True
            row.revision += 1
            row.save(update_fields=["preserved", "revision"])
            continue
        if row.preserved or row.rescheduled_at or row.schedule_state!=EventOccurrence.State.SCHEDULED:
            continue
        key=(row.slot_key,row.nominal_local_date)
        if key in expected:
            starts,ends=expected[key]
            if (row.effective_start_at,row.effective_end_at)!=(starts,ends):
                row.effective_start_at,row.effective_end_at=starts,ends
                row.revision+=1
                row.save(update_fields=["effective_start_at","effective_end_at","revision"])
        else:
            row.schedule_state=EventOccurrence.State.CANCELLED
            row.revision+=1
            row.save(update_fields=["schedule_state","revision"])
    return rule

@transaction.atomic
def materialize(*,event_id,start,end):
    today=local_today()
    if not 0<(end-start).days<=MAX_WINDOW_DAYS or start<today or end>today+timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError("Materialize only within the next 90 local calendar days.")
    event=Event.objects.select_for_update().get(pk=event_id)
    if event.kind!=Event.Kind.RECURRING:
        raise ValidationError("Only recurring events can be materialized.")
    rules=RecurrenceRule.objects.filter(event=event,effective_from__lt=end).filter(
        Q(effective_to__isnull=True)|Q(effective_to__gt=start)).prefetch_related("slots").order_by("effective_from")
    count=0
    for rule in rules:
        for (slot_key,date),(starts,ends) in _expected(rule,list(rule.slots.all()),start,end).items():
            _,created=EventOccurrence.objects.get_or_create(event=event,slot_key=slot_key,nominal_local_date=date,defaults={
                "effective_start_at":starts,"effective_end_at":ends,"schedule_state":EventOccurrence.State.SCHEDULED})
            count+=int(created)
    return count

@transaction.atomic
def cancel_occurrence(*,occurrence_id,expected_revision):
    row=EventOccurrence.objects.select_for_update().get(public_id=occurrence_id)
    if row.revision!=expected_revision:
        raise ValidationError("Stale occurrence version.")
    if row.schedule_state==EventOccurrence.State.CANCELLED:
        return row
    if row.effective_start_at is None or row.effective_end_at is None:
        # Keep previous dates or explicitly resolve postponed-without-date first.
        raise ValidationError("Cancellation without known date needs the history workflow.")
    row.schedule_state=EventOccurrence.State.CANCELLED
    row.revision+=1
    row.save(update_fields=["schedule_state","revision"])
    return row
