"""Review a forward weekly rule change against every materialized future meeting."""
from datetime import date, time, timedelta
from uuid import UUID

from django.core import signing
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.utils import timezone

from apps.accounts.editorial import editor
from .editorial import record
from apps.content.models import Announcement, AnnouncementRevision
from .models import Event, RecurrenceRule
from .recurrence import _expected, _validate_slot, local_today, publish_rule


def parse(data):
    start = date.fromisoformat(data["start"])
    if data["stop"] == "9999-12-31" or not 1 <= data["weeks"] <= 52:
        raise ValidationError("Проверьте окончание и интервал расписания.")
    stop = date.fromisoformat(data["stop"]) + timedelta(days=1) if data["stop"] else None
    if not local_today() < start <= local_today() + timedelta(days=90):
        raise ValidationError("Выберите дату с завтрашнего дня в пределах 90 дней.")
    if stop and stop <= start:
        raise ValidationError("Окончание не может быть раньше начала.")
    slots = [dict(weekday=row["day"], local_start_time=time.fromisoformat(row["clock"]),
                  duration_seconds=row["minutes"] * 60, slot_key=UUID(row["key"]) if row["key"] else None)
             for row in data["slots"]]
    return start, stop, slots


def inspect(event, data):
    if event.status != "published" or event.kind != "recurring" or event.registration_mode != "none":
        raise ValidationError("Для изменения необходима опубликованная серия со свободным входом.")
    start, stop, slots = parse(data)
    previous = event.recurrence_rules.order_by("-effective_from").first()
    if not previous or start <= previous.effective_from:
        raise ValidationError("Новая версия должна начинаться после начала последней версии расписания.")
    if data["weeks"] != previous.interval_weeks:
        raise ValidationError("Нельзя менять интервал существующей серии.")
    old = {s.slot_key: s.weekday for s in previous.slots.all()}
    keys = [s["slot_key"] for s in slots if s["slot_key"]]
    if len(set(keys)) != len(keys) or any(s["slot_key"] and old.get(s["slot_key"]) != s["weekday"] for s in slots):
        raise ValidationError("Для другого дня недели удалите прежнюю строку и добавьте новую.")
    if not 1 <= len(slots) <= 14 or len({(s["weekday"], s["local_start_time"]) for s in slots}) != len(slots):
        raise ValidationError("Укажите от 1 до 14 разных сочетаний дня и времени.")
    rule = RecurrenceRule(event=event, effective_from=start, effective_to=stop,
                          anchor_date=start, interval_weeks=data["weeks"])
    end = start + timedelta(days=90)
    expected = _expected(rule, [_validate_slot(s) for s in slots], start, end)
    if not expected:
        raise ValidationError("В ближайшие 90 дней по такому правилу нет встреч.")
    existing = list(event.occurrences.filter(nominal_local_date__gte=start).order_by("nominal_local_date", "pk")[:201])
    if len(existing) > 200 or any(row.nominal_local_date >= end for row in existing):
        raise ValidationError("Есть привязки за пределами проверяемого периода. Измените отдельные встречи.")
    links_by_row = {row.pk: set() for row in existing}
    for ref, pk, version in Announcement.objects.filter(occurrence_id__in=links_by_row.keys()).values_list(
            "occurrence_id", "pk", "generation"):
        links_by_row[ref].add((pk, version))
    for ref, pk, version in AnnouncementRevision.objects.filter(
            occurrence_id__in=links_by_row.keys(), phase__in=["draft", "scheduled"]).values_list(
            "occurrence_id", "announcement_id", "announcement__generation"):
        links_by_row[ref].add((pk, version))
    changed = []
    state = []
    for row in existing:
        proposed = expected.get((row.slot_key, row.nominal_local_date))
        fixed = (row.preserved or row.rescheduled_at or row.schedule_state != "scheduled" or
                 (row.effective_start_at and row.effective_start_at <= timezone.now()))
        if fixed or data["keep"]:
            effect = "Сохранится как исключение"
        elif not proposed:
            effect = "Будет отменена"
        elif proposed == (row.effective_start_at, row.effective_end_at):
            effect = "Без изменений"
        else:
            effect = "Новое время"
        links = sorted(links_by_row[row.pk])
        state.append([row.pk, row.revision, effect, [list(pair) for pair in links]])
        changed.append({"row": row, "effect": effect, "proposed": proposed if effect == "Новое время" else None,
                        "links": len(links)})
    return state, changed, sorted(expected.values())[:6]


def authorize(key, event, *, write=False, cancel=False):
    required = ["event.manage", "event.publish"]
    if cancel:
        required.append("event.cancel")
    session, grants = editor(key, required, write=write, event_id=event.pk)
    if not set(required) <= grants.keys():
        raise PermissionDenied
    return session


def review(key, event, data):
    authorize(key, event)
    state, changed, sample = inspect(event, data)
    if not data["keep"]:
        authorize(key, event, cancel=True)
    token = signing.dumps([event.pk, event.generation, data, state], salt=f"series.{key}", compress=True)
    return token, changed, sample


@transaction.atomic
def apply(key, event, token):
    try:
        pk, version, data, state = signing.loads(token, salt=f"series.{key}", max_age=300)
    except signing.BadSignature:
        raise ValidationError("Подтверждение устарело. Повторите проверку.")
    if pk != event.pk:
        raise PermissionDenied
    session = authorize(key, event, write=True, cancel=not data["keep"])
    event = Event.objects.select_for_update().get(pk=pk)
    if event.generation != version or inspect(event, data)[0] != state:
        raise ValidationError("Состав встреч или связи изменились. Проверьте последствия ещё раз.")
    start, stop, slots = parse(data)
    rule = publish_rule(event_id=pk, effective_from=start, anchor_date=start, interval_weeks=data["weeks"],
                        slots=slots, effective_to=stop, keep_existing=data["keep"])
    record(event, session.staff.account.public_id, "rule", rule.version)
    return rule
