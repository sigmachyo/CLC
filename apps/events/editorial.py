"""Transactional event revisions. Published dates belong to occurrences."""
from datetime import timedelta

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from apps.accounts.editorial import editor
from apps.accounts.mfa import current_grants
from apps.accounts.models import Account, StaffAccess, PermissionGrant
from apps.accounts.policy import valid_session
from apps.accounts.verification import _require_sandbox
from .models import Event, EventRevision, EventAudit, EventOccurrence
from .recurrence import publish_rule, MAX_WINDOW_DAYS

CAPS = ("event.view", "event.manage", "event.publish", "event.cancel")
COPY = ("title", "summary", "description", "category_id", "default_location_id", "online_description",
        "registration_mode", "show_in_calendar", "show_on_home", "is_main_service")
TIMES = ("starts_at", "ends_at", "interval_weeks")


def allowed_events(key):
    _require_sandbox()
    now = timezone.now()
    session = valid_session(key, now)
    if not session:
        raise PermissionDenied
    grants = current_grants(session.staff, now).filter(capability__in=CAPS).exclude(scope_type="occurrence")
    global_caps = set(grants.filter(scope_type="global").values_list("capability", flat=True))
    if global_caps:
        return Event.objects.all(), "event.manage" in global_caps
    if not grants.exists():
        raise PermissionDenied
    return Event.objects.filter(pk__in=grants.values("event_id")), False


def record(event, actor, action, version=None, occurrence=None, before=(None, None)):
    event.generation += 1
    event.save()
    EventAudit.objects.create(event=event, actor=actor, generation=event.generation, action=action,
                              version=version, occurrence=occurrence, previous_start=before[0], previous_end=before[1])


def fields(source, names=COPY):
    return {name: getattr(source, name) for name in names}


def validate_release(event, draft, now):
    if not draft.title.strip() or not draft.description.strip():
        raise ValidationError("Для публикации заполните название и описание.")
    if draft.category_id and not draft.category.enabled:
        raise ValidationError("Категория недоступна.")
    if draft.default_location_id and not draft.default_location.publicly_permitted:
        raise ValidationError("Место больше не разрешено к показу.")
    if not draft.default_location_id and not draft.online_description.strip():
        raise ValidationError("Укажите подтверждённое место или описание онлайн-участия.")
    from django.conf import settings
    if event.occurrences.filter(admission__isnull=False).exists() and event.registration_mode!=draft.registration_mode:
        raise ValidationError("Режим участия уже настроен для встречи.")
    if draft.registration_mode != "none" and not (settings.ENABLE_REGISTRATION_SANDBOX and
            (draft.registration_mode=="free" or (settings.ENABLE_FINANCE_SANDBOX and draft.registration_mode=="paid")) and event.kind!="recurring" and not draft.interval_weeks):
        raise ValidationError("В этом режиме публикация с регистрацией недоступна.")
    if event.occurrences.exists() or event.recurrence_rules.exists():
        if event.kind == "one_off" and not event.occurrences.filter(
                schedule_state="scheduled", effective_end_at__gt=now).exists():
            raise ValidationError("Сначала проверьте дату и состояние встречи.")
        return
    if not draft.starts_at or not draft.ends_at or draft.starts_at <= now or draft.ends_at <= draft.starts_at:
        raise ValidationError("Укажите будущие дату и время, затем окончание встречи.")
    if draft.interval_weeks:
        if (timezone.localdate(draft.starts_at) - timezone.localdate(now)).days >= MAX_WINDOW_DAYS:
            raise ValidationError("Первая регулярная встреча должна быть в ближайшие 90 дней.")
        if draft.ends_at - draft.starts_at > timedelta(days=7):
            raise ValidationError("Регулярная встреча не может длиться больше недели.")


def apply_revision(event, draft, now):
    validate_release(event, draft, now)
    event.cover_id = draft.cover_id
    for name in COPY:
        setattr(event, name, getattr(draft, name))
    if not event.occurrences.exists() and not event.recurrence_rules.exists():
        if draft.interval_weeks:
            start = timezone.localtime(draft.starts_at)
            event.kind = "recurring"
            event.save(update_fields=["kind"])
            publish_rule(event_id=event.pk, effective_from=start.date(), anchor_date=start.date(),
                interval_weeks=draft.interval_weeks, slots=[dict(weekday=start.isoweekday(),
                    local_start_time=start.time(), duration_seconds=int((draft.ends_at-draft.starts_at).total_seconds()))])
        else:
            EventOccurrence.objects.create(event=event, effective_start_at=draft.starts_at,
                                           effective_end_at=draft.ends_at)
    event.status = "published"
    event.live_version = draft.number
    draft.phase = "published"
    draft.save(update_fields=["phase"])


def check_cover(revision, verified, instant):
    if revision.cover_id and (revision.cover_id != verified or not revision.cover.available_at(instant)):
        raise ValidationError("Обложка недоступна. Снимите или замените её.")


def mutate(key, slug, generation, action, *, data=None, number=None, due=None, create=False):
    verified = None
    if action == "publish":
        from apps.content.notices import verified_cover
        event_id = Event.objects.filter(slug=slug).values_list("pk", flat=True).first()
        editor(key, ["event.publish"], event_id=event_id)
        verified = verified_cover(EventRevision.objects.filter(
            event_id=event_id, event__generation=generation, phase="draft"))
    return _mutate(key, slug, generation, action, verified, data=data, number=number, due=due, create=create)


@transaction.atomic
def _mutate(key, slug, generation, action, verified, *, data=None, number=None, due=None, create=False):
    if action not in ("save", "restore", "publish", "hide", "archive", "unschedule"):
        raise ValidationError("Неизвестное действие.")
    cap = "event.manage" if action in ("save", "restore") else "event.publish"
    event_id = Event.objects.filter(slug=slug).values_list("pk", flat=True).first()
    session, grants = editor(key, [cap], write=True, event_id=event_id)
    actor = session.staff.account.public_id
    if create and action == "save" and generation == 0:
        event, created = Event.objects.select_for_update().get_or_create(slug=slug, defaults={"title": data["title"]})
        if not created:
            raise ValidationError("Такой черновик уже создан.")
    else:
        event = Event.objects.select_for_update().filter(pk=event_id).first()
    if not event or event.generation != generation:
        raise ValidationError("Мероприятие изменилось. Обновите страницу.")
    now = timezone.now()
    draft = event.versions.filter(phase="draft").first()
    scheduled = event.versions.filter(phase="scheduled").first()
    if action in ("save", "restore"):
        source = None
        if action == "restore":
            source = event.versions.filter(number=number, phase__in=["published", "blocked", "cancelled"]).first()
            if not source:
                raise ValidationError("Версия не найдена.")
            data = fields(source, COPY + TIMES)
        if event.occurrences.exists() or event.recurrence_rules.exists():
            if not source and any(data.get(field) for field in TIMES):
                raise ValidationError("Используйте изменение расписания для уже созданных встреч.")
            data.update(dict.fromkeys(TIMES))
        if not source and data.get("interval_weeks") not in (None, 1, getattr(draft or scheduled, "interval_weeks", None)):
            raise ValidationError("Выберите разовую или еженедельную встречу.")
        if draft and fields(draft, COPY + TIMES) == data and not source:
            return event
        if not draft:
            last = event.versions.aggregate(last=Max("number"))["last"] or 0
            draft = EventRevision(event=event, number=last+1)
            draft.cover_id = scheduled.cover_id if scheduled else event.cover_id
        if source:
            draft.cover_id = source.cover_id
        for field in COPY + TIMES:
            setattr(draft, field, data[field])
        draft.author = actor
        if source:
            draft.source_number = source.number
        draft.full_clean()
        draft.save()
        number = draft.number
    elif action == "publish":
        if not draft or draft.number != number or scheduled:
            raise ValidationError("Проверьте версию черновика и запланированные изменения.")
        if due:
            grant = grants[cap]
            if timezone.is_naive(due) or due <= now or (grant.valid_until and due >= grant.valid_until):
                raise ValidationError("Выберите будущее время до истечения права на публикацию.")
            check_cover(draft, verified, due)
            validate_release(event, draft, due)
            draft.phase, draft.due, draft.grant = "scheduled", due, grant
            draft.grant_version, draft.access_version = grant.revision, session.access_version
            draft.save(update_fields=["phase", "due", "grant", "grant_version", "access_version"])
            action = "schedule"
        else:
            check_cover(draft, verified, now)
            apply_revision(event, draft, now)
    else:
        if scheduled:
            scheduled.phase = "cancelled"
            scheduled.save(update_fields=["phase"])
            record(event, actor, "unschedule", scheduled.number)
        if action == "unschedule":
            if not scheduled:
                raise ValidationError("Публикация не запланирована.")
            return event
        if event.status != "published" and not (event.status == "hidden" and action == "archive"):
            raise ValidationError("Здесь нет действующей публикации.")
        event.status = "hidden" if action == "hide" else "archived"
        number = event.live_version
    record(event, actor, action, number)
    return event


def activate(pk):
    from apps.content.notices import verified_cover
    _require_sandbox()
    verified = verified_cover(EventRevision.objects.filter(pk=pk, phase="scheduled"))
    return _activate(pk, verified)


@transaction.atomic
def _activate(pk, verified):
    _require_sandbox()
    ref = EventRevision.objects.filter(pk=pk, phase="scheduled").values_list(
        "grant__staff__account_id", "event_id").first()
    if not ref:
        return False
    owner = Account.objects.select_for_update().get(pk=ref[0])
    staff = StaffAccess.objects.select_for_update().get(account=owner)
    event = Event.objects.select_for_update().get(pk=ref[1])
    now = timezone.now()
    rev = event.versions.filter(pk=pk, phase="scheduled", due__lte=now).first()
    if not rev:
        return False
    grant = PermissionGrant.objects.filter(Q(scope_type="global") | Q(scope_type="event", event=event),
        pk=rev.grant_id, staff=staff, revision=rev.grant_version, capability="event.publish",
        valid_from__lte=now, revoked_at=None).first()
    ok = bool(grant and (not grant.valid_until or grant.valid_until > now) and staff.status == "active"
              and staff.access_version == rev.access_version and owner.is_active
              and owner.emails.filter(verified_at__isnull=False).exists())
    if ok:
        try:
            with transaction.atomic():
                check_cover(rev, verified, now)
                apply_revision(event, rev, now)
        except ValidationError:
            event.refresh_from_db()
            ok = False
    if not ok:
        rev.phase = "blocked"
        rev.save(update_fields=["phase"])
    record(event, owner.public_id, "activate" if ok else "blocked", rev.number)
    return ok
