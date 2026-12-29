"""One-meeting changes. A signed review is bound to the exact session and affected rows."""
from datetime import datetime
from uuid import UUID

from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.editorial import editor
from apps.church.models import Location
from apps.content.models import Announcement, AnnouncementRevision
from .editorial import record
from .models import Event, EventAudit
from .resolver import resolve

ACTIONS = {"move": "Перенести время или место", "postpone": "Отложить без даты", "cancel": "Отменить встречу"}


def reference(row):
    return str(row.public_id) if row.pk else f"{row.slot_key}:{row.nominal_local_date}"


def lookup(event, ref):
    if ":" in ref:
        slot, day = ref.split(":", 1)
        row = resolve(event, slot, day)
    else:
        try:
            row = event.occurrences.filter(public_id=UUID(ref)).first()
        except ValueError:
            row = None
    if not row:
        raise ValidationError("Эта дата недоступна.")
    return row


def affected(row):
    if not row.pk:
        return []
    refs = AnnouncementRevision.objects.filter(occurrence=row, phase__in=["draft", "scheduled"])
    return list(Announcement.objects.filter(Q(occurrence=row) | Q(pk__in=refs.values("announcement_id")))
                .order_by("pk").values_list("pk", "generation"))


def paid_move(event):
    return (event.registration_mode == "paid" and settings.ENABLE_REGISTRATION_SANDBOX
            and settings.ENABLE_FINANCE_SANDBOX)


def impact(event, row, start):
    if not paid_move(event):
        return None
    from apps.registration.models import Admission, Ticket
    from apps.registration.services import active_count
    policy = Admission.objects.filter(occurrence=row).first()
    if not policy or not policy.ticketed:
        raise ValidationError("Настройте выдачу билетов.")
    if policy.orders.filter(state__in=["pending", "review"]).exists():
        raise ValidationError("Сначала завершите сверку незакрытых заказов.")
    if Ticket.objects.filter(participant__booking__admission=policy, checked_at__isnull=False).exists():
        raise ValidationError("После начала допуска перенос недоступен.")
    if start < policy.closes_at or not policy.checkin_start <= start < policy.checkin_end:
        raise ValidationError("Проверьте сроки регистрации и допуска для нового начала.")
    return [policy.generation, active_count(policy)]


def requirements(action, event):
    if action not in ACTIONS:
        raise ValidationError("Неизвестная операция.")
    if paid_move(event):
        return ["event.manage", "event.publish", "registration.manage"]
    return ["event.cancel"] if action == "cancel" else ["event.manage", "event.publish"]


def check(event, row, action, start, end, location):
    if event.status != "published" or (event.registration_mode != "none" and not (paid_move(event) and action == "move")):
        raise ValidationError("Для этой встречи операция недоступна.")
    if row.schedule_state == "cancelled" or (row.effective_start_at and row.effective_start_at <= timezone.now()):
        raise ValidationError("Встреча уже началась или отменена.")
    if action == "postpone" and not row.effective_start_at:
        raise ValidationError("Дата уже уточняется.")
    if action == "move":
        if not start or not end or timezone.is_naive(start) or timezone.is_naive(end) or start <= timezone.now() or end <= start:
            raise ValidationError("Укажите будущие время начала и окончания.")
        if location and not Location.objects.filter(pk=location, approved=True, verified_at__isnull=False,
                                                      withdrawn_at=None).exists():
            raise ValidationError("Место больше не разрешено к показу.")
        if not location and not event.online_description and not (event.default_location and event.default_location.publicly_permitted):
            raise ValidationError("Укажите доступное место проведения.")
        if event.occurrences.exclude(pk=row.pk).filter(effective_start_at=start, schedule_state="scheduled").exists():
            raise ValidationError("В это время уже есть встреча.")
        if event.kind == "recurring":
            from .resolver import virtual
            from datetime import timedelta
            day = timezone.localdate(start)
            if any(r.effective_start_at == start and (r.slot_key, r.nominal_local_date) !=
                   (row.slot_key, row.nominal_local_date) for r in virtual(day, day+timedelta(days=1), filters={"event_id": event.pk})):
                raise ValidationError("Новое время совпадает с другой встречей расписания.")


def review(key, event, ref, action, start=None, end=None, location=None):
    row = lookup(event, ref)
    required = requirements(action, event)
    _, grants = editor(key, required, event_id=event.pk, occurrence_id=row.pk)
    if not set(required) <= grants.keys():
        raise PermissionDenied
    check(event, row, action, start, end, location)
    links = affected(row)
    data = {"impact": impact(event, row, start), "event": event.pk, "generation": event.generation, "ref": ref, "revision": row.revision,
            "action": action, "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
            "location": location, "links": links}
    return signing.dumps(data, salt=f"meeting-change.{key}"), len(links)


@transaction.atomic
def apply(key, token, event_id):
    try:
        data = signing.loads(token, salt=f"meeting-change.{key}", max_age=300)
    except signing.BadSignature:
        raise ValidationError("Подтверждение устарело. Повторите проверку.")
    if event_id != data["event"]:
        raise PermissionDenied
    action = data["action"]
    original = Event.objects.get(pk=event_id)
    required = requirements(action, original)
    row = lookup(original, data["ref"])
    session, grants = editor(key, required, write=True, event_id=event_id, occurrence_id=row.pk)
    if not set(required) <= grants.keys():
        raise PermissionDenied
    event = Event.objects.select_for_update().get(pk=event_id)
    row = lookup(event, data["ref"])
    if row.pk:
        row = event.occurrences.select_for_update().get(pk=row.pk)
    if (event.generation != data["generation"] or row.revision != data["revision"]
            or [list(link) for link in affected(row)] != data["links"]):
        raise ValidationError("Изменились расписание или связанные объявления. Проверьте последствия заново.")
    start = datetime.fromisoformat(data["start"]) if data["start"] else None
    end = datetime.fromisoformat(data["end"]) if data["end"] else None
    check(event, row, action, start, end, data["location"])
    if (not set(requirements(action, event)) <= grants.keys()
            or data.get("impact") != impact(event, row, start)):
        raise ValidationError("Условия или число участников изменились. Повторите проверку.")
    before = row.effective_start_at, row.effective_end_at
    if action == "cancel":
        if not row.effective_start_at:
            prior = EventAudit.objects.filter(occurrence=row, action="postpone").order_by("-generation").first()
            if not prior or not prior.previous_start:
                raise ValidationError("Нет подтверждённой исходной даты.")
            row.effective_start_at, row.effective_end_at = prior.previous_start, prior.previous_end
        row.schedule_state = "cancelled"
    else:
        row.rescheduled_at = timezone.now()
        if action == "postpone":
            row.effective_start_at = row.effective_end_at = None
            row.schedule_state = "postponed"
        else:
            row.effective_start_at, row.effective_end_at = start, end
            row.location_override_id = data["location"]
            row.schedule_state = "scheduled"
    row.revision += 1
    row.full_clean()
    row.save()
    record(event, session.staff.account.public_id, action, event.live_version, row, before)
    if paid_move(event):
        from apps.billing.notifications import enqueue_move
        enqueue_move(row)
    return row
