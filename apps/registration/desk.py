"""Scoped on-site registration without simulated contact information."""
from datetime import timedelta

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.editorial import editor
from apps.events.models import EventOccurrence
from .models import Admission, Booking, RegistrationAudit, Registration, Ticket, TicketAudit
from .services import guard, meeting_lock, active_count, TERMS
from .tickets import issue

CAPS=("checkin.scan","checkin.lookup","checkin.correct","desk.register")


def assigned_meetings(grants, now):
    allowed = grants.filter(capability__in=CAPS, scope_type="occurrence")
    return EventOccurrence.objects.filter(pk__in=allowed.values("occurrence_id"),
        event__status="published", schedule_state="scheduled", admission__ticketed=True,
        admission__checkin_end__gt=now).select_related("event").order_by("effective_start_at", "pk")[:50]


def permission(key,row,caps,write=False):
    guard()
    return editor(key,caps,write=write,event_id=row.event_id,occurrence_id=row.pk)


def window(policy,row):
    now=timezone.now()
    return (policy.ticketed and row.schedule_state=="scheduled" and row.event.status=="published"
            and row.event.registration_mode=="free" and policy.checkin_start<=now<policy.checkin_end)


@transaction.atomic
def register(key,occurrence,operation,version,participants,terms):
    session,_=permission(key,occurrence,["desk.register"],True)
    actor=session.staff.account.public_id
    row=meeting_lock(occurrence)
    policy=Admission.objects.select_for_update().get(occurrence=row)
    existing=Booking.objects.filter(operation=operation).first()
    if existing:
        if existing.admission_id!=policy.pk or existing.staff_actor!=actor:
            raise PermissionDenied
        return existing
    if not window(policy,row) or not policy.on_site or version!=policy.generation or terms!=TERMS:
        raise ValidationError("Запись на стойке недоступна или условия изменились.")
    if not 1<=len(participants)<=policy.per_booking or (policy.capacity is not None and
            active_count(policy)+len(participants)>policy.capacity):
        raise ValidationError("Проверьте количество участников и наличие мест.")
    booking=Booking.objects.create(operation=operation,admission=policy,channel="desk",staff_actor=actor,
        email="",owner_digest="",verified_at=None,access_until=timezone.now()+timedelta(minutes=15),terms_version=TERMS)
    rows=[]
    for i,person in enumerate(participants,1):
        first,last=person.get("first_name","").strip(),person.get("last_name","").strip()
        if policy.named and (not first or not last or max(len(first),len(last))>80):
            raise ValidationError("Проверьте имя и фамилию каждого участника.")
        rows.append(Registration(booking=booking,position=i,first_name=first if policy.named else "",
                                 last_name=last if policy.named else ""))
    Registration.objects.bulk_create(rows)
    issue(rows)
    RegistrationAudit.objects.create(admission=policy,generation=policy.generation,action="confirm",
                                    booking=booking,actor=actor)
    return booking


def lookup(key,row,text):
    permission(key,row,["checkin.lookup"])
    text=text.strip()
    if not 3<=len(text)<=80:
        raise ValidationError("Для поиска введите от 3 до 80 символов.")
    return Ticket.objects.filter(participant__booking__admission__occurrence=row).filter(
        Q(number=text.upper())|Q(participant__first_name__iexact=text)|Q(participant__last_name__iexact=text)
        ).values("id","number","participant__first_name","participant__last_name","checked_at","revoked_at",
                 "generation").order_by("number")[:10]


@transaction.atomic
def correct(key,occurrence,pk,version,reason):
    session,_=permission(key,occurrence,["checkin.correct"],True)
    row=meeting_lock(occurrence)
    policy=Admission.objects.select_for_update().get(occurrence=row)
    item=Ticket.objects.select_for_update(of=("self",)).filter(pk=pk,
        participant__booking__admission=policy).first()
    if not item or item.generation!=version or not item.checked_at or item.revoked_at or not window(policy,row):
        raise ValidationError("Отметка недоступна для исправления.")
    if reason not in ("wrong_person","test_scan"):
        raise ValidationError("Укажите основание исправления.")
    TicketAudit.objects.create(ticket=item,generation=version,action="correct",
                               actor=session.staff.account.public_id,reason=reason)
    item.generation+=1
    item.checked_at=item.checked_by=None
    item.save()
