"""One public read model, separate authorized source observations. No discovery on page view."""
import json
from datetime import datetime, time, timedelta

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from webauthn import options_to_json
from webauthn.helpers.exceptions import WebAuthnException

from apps.accounts.editorial import editor
from apps.accounts.models import StaffPasskey
from apps.accounts.policy import valid_session
from apps.accounts.passkeys import assertion_options, verify_assertion
from apps.events.models import EventOccurrence, Event
from .models import Broadcast, BroadcastSource, BroadcastAudit
from .services import identity, link, playback

CAPS = ("live.view","live.configure","live.override")
ACTIONS = {"bind":"Привязать проверенный источник", "live":"Подтвердить эфир на 4 часа",
           "extend":"Продлить эфир на один час",
           "ended":"Подтвердить окончание", "block":"Отозвать источник", "hide":"Скрыть сеанс"}
REASONS = {"extend":"Повторно проверен продолжающийся эфир","bind":"Официальная привязка проверена", "live":"Лично проверен текущий публичный эфир",
           "ended":"Окончание подтверждено на площадке", "block":"Отзыв права или неверная ссылка",
           "hide":"Аварийное скрытие сеанса"}


def eligible():
    return Broadcast.objects.filter(hidden=False,occurrence__schedule_state="scheduled",
                                    occurrence__event__status="published")


def snapshot(now=None):
    now = now or timezone.now()
    rows = BroadcastSource.objects.filter(broadcast__in=eligible(),meeting_revision=F("broadcast__occurrence__revision"),state="live",observed_at__lte=now,
        expires_at__gt=now).select_related("broadcast__occurrence__event").order_by("priority","pk")[:30]
    sources = []
    selected = None
    for row in rows:
        url = link(row)
        if not url or (selected and selected.pk!=row.broadcast_id):
            continue
        selected = row.broadcast
        sources.append({**playback(row), "expires": row.expires_at})
    if selected:
        return dict(title=selected.occurrence.event.title,sources=sources)
    return None


def scheduled():
    return EventOccurrence.objects.filter(broadcast__in=eligible().filter(
        bindings__state__in=["unknown","live"]),effective_start_at__gt=timezone.now()).select_related(
        "event__default_location","event__category","location_override").order_by("effective_start_at","pk")[:5]


def weekly_service_start():
    """Regular Sunday service shown in the church's public schedule."""
    now = timezone.localtime()
    day = now.date() + timedelta(days=(6 - now.weekday()) % 7)
    start = datetime.combine(day, time(11), now.tzinfo)
    return start if start >= now else start + timedelta(days=7)


class MeetingChoice(forms.ModelChoiceField):
    def label_from_instance(self,obj):
        return f"{obj.event.title} · {timezone.localtime(obj.effective_start_at):%d.%m.%Y %H:%M}"


class Binding(forms.Form):
    occurrence = MeetingChoice(label="Проведение",queryset=EventOccurrence.objects.none())
    url = forms.CharField(label="Официальная HTTPS-ссылка на эфир",max_length=400)
    priority = forms.IntegerField(label="Приоритет (меньше — раньше)",min_value=1,max_value=100,initial=10)

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields["occurrence"].queryset = EventOccurrence.objects.filter(event__status="published",
            schedule_state="scheduled",effective_end_at__gt=timezone.now()).select_related("event").order_by(
            "effective_start_at","pk")

    def clean_url(self):
        provider,code = identity(self.cleaned_data["url"])
        if provider not in ("youtube","rutube","vk"):
            raise ValidationError("Выберите RUTUBE или YouTube.")
        return provider,code


def authorize(key,action,write=False):
    if action not in ACTIONS:
        raise ValidationError("Неизвестное действие.")
    cap = "live.configure" if action=="bind" else "live.override"
    session = valid_session(key,timezone.now(),high_risk=True)
    if not session or session.method!="webauthn":
        raise PermissionDenied
    return editor(key,[cap],write=write)


def validate_transition(row, action, occurrence, now):
    if action == "live" and row.state != "unknown":
        raise ValidationError("Источник уже подтверждался.")
    if action == "extend" and (
        row.state != "live" or row.meeting_revision != occurrence.revision
        or not row.observed_at <= now < row.expires_at or row.extended
    ):
        raise ValidationError("Продлить можно только действующее подтверждение и только один раз.")


def review(key,action,occurrence,source=None,binding=None):
    session,grants = authorize(key,action)
    options = assertion_options(session.staff)
    if not options:
        raise PermissionDenied
    broadcast = Broadcast.objects.filter(occurrence=occurrence).first()
    if broadcast and broadcast.hidden:
        raise ValidationError("Сеанс скрыт.")
    if action=="bind":
        row = BroadcastSource(provider=binding[0],external_id=binding[1],priority=binding[2])
    else:
        if not broadcast:
            raise ValidationError("Сеанс недоступен.")
        row = broadcast.bindings.filter(pk=source).exclude(state="blocked").first()
        if not row:
            raise ValidationError("Источник недоступен.")
        validate_transition(row, action, occurrence, timezone.now())
    grant = next(iter(grants.values()))
    intent = dict(action=action,occurrence=occurrence.pk,revision=occurrence.revision,event=occurrence.event_id,
        generation=broadcast.generation if broadcast else 0,source=row.pk,binding=binding,
        challenge=options.challenge.hex(),grant=grant.pk,grant_version=grant.revision)
    return dict(token=signing.dumps(intent,salt=f"live.{key}"),options=json.loads(options_to_json(options)),
                reason=REASONS[action],url=link(row),label=ACTIONS[action],meeting=occurrence)


@transaction.atomic
def confirm(key,token,credential):
    try:
        data = signing.loads(token,salt=f"live.{key}",max_age=90)
    except signing.BadSignature:
        raise ValidationError("Подтверждение устарело.")
    action = data["action"]
    session,grants = authorize(key,action,write=True)
    grant = next(iter(grants.values()))
    if grant.pk!=data["grant"] or grant.revision!=data["grant_version"]:
        raise PermissionDenied
    try:
        if not credential or len(credential)>32768:
            raise ValueError
        verify_assertion(session.staff.account,session.staff,credential,bytes.fromhex(data["challenge"]))
    except (WebAuthnException, ValueError, TypeError, KeyError, IndexError, AttributeError,StaffPasskey.DoesNotExist):
        raise ValidationError("Проверка ключа не пройдена.")
    event = Event.objects.select_for_update().get(pk=data["event"])
    meeting = EventOccurrence.objects.select_for_update().get(pk=data["occurrence"],event=event)
    if meeting.revision!=data["revision"] or (action in ("bind","live","extend") and (
            event.status!="published" or meeting.schedule_state!="scheduled")):
        raise ValidationError("Встреча изменилась или недоступна.")
    broadcast, _ = Broadcast.objects.select_for_update().get_or_create(occurrence=meeting)
    if broadcast.hidden or broadcast.generation!=data["generation"]:
        raise ValidationError("Состояние сеанса изменилось.")
    now = timezone.now()
    if action=="bind":
        platform,code,priority = data["binding"]
        try:
            row = BroadcastSource.objects.create(broadcast=broadcast,provider=platform,
                                                  external_id=code,priority=priority)
        except IntegrityError:
            raise ValidationError("Источник уже привязан.")
    else:
        row = broadcast.bindings.select_for_update().get(pk=data["source"])
        if row.state=="blocked" or (row.state=="ended" and action=="live"):
            raise ValidationError("Источник уже закрыт.")
        validate_transition(row, action, meeting, now)
        if action=="extend":
            row.expires_at += timedelta(hours=1)
            row.extended = True
            row.save(update_fields=["expires_at", "extended"])
        elif action=="hide":
            broadcast.hidden=True
        else:
            row.state = "blocked" if action=="block" else action
            row.observed_at = now
            row.meeting_revision = meeting.revision
            row.expires_at = now+timedelta(hours=4) if action=="live" else None
            row.save()
    broadcast.generation+=1
    broadcast.save()
    BroadcastAudit.objects.create(broadcast=broadcast,source=row,generation=broadcast.generation,
        actor=session.staff.account.public_id,action=action,reason=REASONS[action])
    return row
