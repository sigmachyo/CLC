"""One public projection per announcement. Scheduled versions require fresh authority."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.accounts.editorial import editor
from apps.accounts.models import Account, PermissionGrant, StaffAccess
from apps.accounts.verification import _require_sandbox
from apps.events.services import upcoming
from .models import Announcement, AnnouncementAudit, AnnouncementRevision

FIELDS = ("title", "summary", "occurrence_id", "destination", "show_from", "show_until", "position", "featured")


def values(revision):
    return {name: getattr(revision, name) for name in FIELDS}


def projection(revision):
    return dict(values(revision), kind="event" if revision.occurrence_id else "information",
                event_id=revision.occurrence.event_id if revision.occurrence_id else None)


def check(revision, now, *, release=False):
    revision.full_clean(exclude=["announcement", "grant", "grant_version", "access_version", "source_number"],
                        validate_unique=False)
    if revision.occurrence_id:
        meeting = upcoming(now).filter(pk=revision.occurrence_id).first()
        if not meeting or meeting.effective_end_at <= revision.show_from:
            raise ValidationError("Выберите опубликованное проведение, которое ещё не завершилось к началу показа.")
        if revision.show_until and revision.show_until > meeting.effective_end_at:
            raise ValidationError("Дата снятия не может быть позже завершения встречи.")
    elif not revision.title.strip() or (release and not revision.summary.strip()):
        raise ValidationError("Заполните заголовок и описание объявления.")
    if release and revision.show_until and revision.show_until <= now:
        raise ValidationError("Этот период закончился. Сохраните черновик с новыми датами.")


def record(item, actor, action, number):
    item.generation += 1
    item.save()
    AnnouncementAudit.objects.create(announcement=item, generation=item.generation,
                                      actor=actor, action=action, number=number)


def publish(item, revision):
    for name, value in projection(revision).items():
        setattr(item, name, value)
    item.status = "published"
    item.live_version = revision.number
    revision.phase = "published"
    revision.save(update_fields=["phase"])


@transaction.atomic
def mutate(key, slug, generation, action, *, data=None, number=None, meeting=None):
    if action not in ("save", "restore", "release", "cancel", "hide"):
        raise ValidationError("Неизвестное действие.")
    cap = "content.edit" if action in ("save", "restore") else "content.publish"
    session, grants = editor(key, [cap], write=True)
    actor = session.staff.account.public_id
    now = timezone.now()
    if action == "save" and meeting and not meeting.pk:
        from apps.events.resolver import pin
        concrete = pin(meeting.event_id, meeting.slot_key, meeting.nominal_local_date)
        if concrete.effective_start_at != meeting.effective_start_at:
            raise ValidationError("Время встречи изменилось. Проверьте расписание.")
        data = dict(data, occurrence_id=concrete.pk)
    if action == "save" and generation == 0:
        candidate = AnnouncementRevision(author=actor, number=1, **data)
        check(candidate, now)
        item, _ = Announcement.objects.select_for_update().get_or_create(
            slug=slug, defaults=projection(candidate))
    else:
        item = Announcement.objects.select_for_update().filter(slug=slug).first()
    if not item or item.generation != generation:
        raise ValidationError("Объявление изменилось. Обновите страницу перед повторной попыткой.")
    draft = item.versions.filter(phase="draft").first()
    scheduled = item.versions.filter(phase="scheduled").first()
    if action in ("save", "restore"):
        source = None
        if action == "restore":
            previous = item.versions.filter(number=number, phase__in=["published", "cancelled", "blocked"]).first()
            if not previous:
                raise ValidationError("Версия недоступна.")
            source = previous.number
            data = values(previous)
        if not draft:
            last = item.versions.aggregate(last=Max("number"))["last"] or 0
            draft = AnnouncementRevision(announcement=item, number=last + 1)
        elif values(draft) == data and not source:
            return item
        for field in FIELDS:
            setattr(draft, field, data[field])
        draft.author = actor
        if source:
            draft.source_number = source
        if not source:
            check(draft, now)
        draft.save()
        number = draft.number
    elif action == "release":
        if not draft or draft.number != number or scheduled:
            raise ValidationError("Проверьте черновик и отмените ранее назначенный показ, если он есть.")
        check(draft, now, release=True)
        if draft.show_from > now:
            grant = grants[cap]
            if grant.valid_until and grant.valid_until <= draft.show_from:
                raise ValidationError("Разрешение истечёт до начала показа.")
            draft.grant, draft.grant_version = grant, grant.revision
            draft.access_version = session.access_version
            draft.phase = "scheduled"
            draft.save(update_fields=["grant", "grant_version", "access_version", "phase"])
            action = "schedule"
        else:
            publish(item, draft)
            action = "publish"
    else:
        if scheduled:
            scheduled.phase = "cancelled"
            scheduled.save(update_fields=["phase"])
            number = scheduled.number
        if action == "cancel" and not scheduled:
            raise ValidationError("Показ не запланирован.")
        if action == "hide":
            if item.status != "published":
                raise ValidationError("Объявление уже снято.")
            if scheduled:
                record(item, actor, "cancel", scheduled.number)
            number = item.live_version
            item.status = "hidden"
    record(item, actor, action, number)
    return item


@transaction.atomic
def activate_notice(pk):
    _require_sandbox()
    ref = AnnouncementRevision.objects.filter(pk=pk, phase="scheduled").values_list(
        "grant__staff__account_id", "announcement_id").first()
    if not ref:
        return False
    owner = Account.objects.select_for_update().get(pk=ref[0])
    staff = StaffAccess.objects.select_for_update().get(account=owner)
    item = Announcement.objects.select_for_update().get(pk=ref[1])
    now = timezone.now()
    revision = item.versions.filter(pk=pk, phase="scheduled", show_from__lte=now).first()
    if not revision:
        return False
    grant = PermissionGrant.objects.filter(pk=revision.grant_id, staff=staff, capability="content.publish",
        scope_type="global", revoked_at=None, revision=revision.grant_version, valid_from__lte=now).first()
    ok = (grant and (not grant.valid_until or grant.valid_until > now) and owner.is_active
          and staff.status == "active" and staff.access_version == revision.access_version
          and owner.emails.filter(verified_at__isnull=False).exists())
    try:
        check(revision, now, release=True)
    except ValidationError:
        ok = False
    if ok:
        publish(item, revision)
    else:
        revision.phase = "blocked"
        revision.save(update_fields=["phase"])
    record(item, owner.public_id, "activate" if ok else "blocked", revision.number)
    return bool(ok)
