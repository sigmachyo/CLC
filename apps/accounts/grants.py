"""Delegate one explicitly allowed exact scope to a pre-appointed colleague."""
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from webauthn.helpers.exceptions import WebAuthnException

from .mfa import audit, current_grants
from .models import (Account, GrantAudit, GrantIntent, PermissionGrant, StaffAccess,
                     StaffChallenge, StaffPasskey, StaffSession)
from .passkeys import assertion_options, verify_assertion
from .policy import valid_session
from .verification import _require_sandbox

DELEGABLE = ("content.view", "content.edit", "event.view", "event.manage",
             "checkin.scan", "checkin.lookup", "desk.register", "media.library", "prayer.moderate")
REASONS = {"assignment": "Назначение задачи", "shift": "Дежурство",
           "change": "Смена обязанностей", "ended": "Задача завершена"}
LABELS = {
    "prayer.moderate": "Молитвенная команда и модерация просьб",
    "content.view": "Просмотр страниц",
    "content.edit": "Редактирование страниц",
    "event.view": "Просмотр мероприятия",
    "event.manage": "Редактирование мероприятия",
    "checkin.scan": "Проверка QR-билетов",
    "checkin.lookup": "Поиск участников на стойке",
    "desk.register": "Регистрация на стойке",
    "media.library": "Просмотр медиатеки",
}


def permission_label(grant):
    meeting = grant.occurrence
    if meeting:
        date = timezone.localtime(meeting.effective_start_at).strftime("%d.%m.%Y %H:%M") if meeting.effective_start_at else ""
        scope = " · ".join(filter(None, (meeting.event.title, date)))
    else:
        scope = grant.event.title if grant.event_id else "Весь сайт"
    return f"{LABELS[grant.capability]} · {scope}"


def manager(session_id, now):
    _require_sandbox()
    session = valid_session(session_id, now, high_risk=True)
    if not session or session.method != "webauthn":
        return None
    if current_grants(session.staff, now).filter(capability="access.manage", scope_type="global").exists():
        return session
    return None


def sources(session, now):
    return current_grants(session.staff, now).filter(delegable=True, capability__in=DELEGABLE)


def same_scope(source):
    return dict(capability=source.capability, scope_type=source.scope_type,
                event_id=source.event_id, occurrence_id=source.occurrence_id)


def within(session, source, until, now):
    if until <= now or (source.valid_until and source.valid_until < until):
        return False
    return current_grants(session.staff, now).filter(capability="access.manage").filter(
        Q(valid_until=None) | Q(valid_until__gte=until)).exists()


def recipient(public_id, session):
    return StaffAccess.objects.filter(
        account__public_id=public_id, account__is_active=True, account__emails__verified_at__isnull=False,
        status__in=["active", "pending"]).exclude(pk=session.staff_id).first()


@transaction.atomic
def prepare(session_id, target_id, source_id, hours, reason, revoke=False):
    now = timezone.now()
    session = manager(session_id, now)
    if not session or reason not in REASONS or not 1 <= hours <= 720:
        return None
    source = sources(session, now).filter(pk=source_id).first()
    if not source:
        return None
    # A pending staff record grants no access. The first grant is issued only
    # after the administrator confirms the change with their key.
    account = Account.objects.select_for_update().filter(public_id=target_id, is_active=True).exclude(
        pk=session.staff.account_id).first()
    if not account or not account.emails.filter(verified_at__isnull=False).exists():
        return None
    target = recipient(target_id, session)
    if not target and (revoke or StaffAccess.objects.filter(account=account).exists()):
        return None
    existing = PermissionGrant.objects.filter(staff=target, revoked_at=None, **same_scope(source)).filter(
        Q(valid_until=None) | Q(valid_until__gt=now)).first()
    if bool(existing) != revoke:
        return None
    if existing and (existing.granted_by_id != session.staff.account_id or existing.delegable
                     or not existing.valid_until):
        return None
    until = existing.valid_until if existing else now + timedelta(hours=hours)
    if not existing and source.capability == "checkin.scan" and source.valid_until:
        until = min(until, source.valid_until)
    if not within(session, source, until, now):
        return None
    options = assertion_options(session.staff)
    if not options:
        return None
    if target is None:
        target = StaffAccess.objects.create(account=account)
    intent, _ = GrantIntent.objects.update_or_create(session=session, defaults=dict(
        target=target, target_version=target.access_version, source=source, revision=source.revision,
        revoke=existing, until=until, reason=reason, challenge=options.challenge,
        expires_at=now + timedelta(seconds=90)))
    return intent, options


@transaction.atomic
def apply(session_id, payload):
    _require_sandbox()
    snapshot = GrantIntent.objects.filter(session_id=session_id).values_list(
        "session__staff_id", "target_id").first()
    if not snapshot:
        return None
    # Serialize both directions of delegation in a consistent order.
    owners = StaffAccess.objects.filter(pk__in=snapshot).values("account_id")
    list(Account.objects.select_for_update().filter(pk__in=owners).order_by("pk"))
    locked = {s.pk: s for s in StaffAccess.objects.select_for_update().filter(
        pk__in=snapshot).order_by("pk")}
    if len(locked) != 2:
        return None
    if not StaffSession.objects.select_for_update().filter(pk=session_id).first():
        return None
    intent = GrantIntent.objects.select_for_update().filter(session_id=session_id, target_id=snapshot[1]).first()
    if not intent:
        return None
    intent.delete()
    now = timezone.now()
    session = manager(session_id, now)
    target = locked[snapshot[1]]
    if not session or intent.expires_at <= now or target.access_version != intent.target_version:
        return None
    source = sources(session, now).select_for_update().filter(pk=intent.source_id, revision=intent.revision).first()
    if (not source or not within(session, source, intent.until, now)
            or not recipient(target.account.public_id, session)):
        return None
    owner = session.staff.account
    existing = PermissionGrant.objects.select_for_update().filter(
        staff=target, revoked_at=None, **same_scope(source)).first()
    expired = None
    if existing and existing.valid_until and existing.valid_until <= now:
        expired, existing = existing, None
    if (existing.pk if existing else None) != intent.revoke_id:
        return None
    if existing and (existing.granted_by_id != owner.pk or existing.delegable or existing.valid_until != intent.until):
        return None
    try:
        if not isinstance(payload, str) or len(payload) > 32768:
            raise ValueError
        verify_assertion(owner, session.staff, payload, intent.challenge)
    except (WebAuthnException, ValueError, TypeError, KeyError, IndexError, AttributeError,
            StaffPasskey.DoesNotExist):
        audit(owner, "grant.confirm.denied")
        return None
    if existing:
        grant = existing
        grant.revoked_at = now
        grant.revision += 1
        grant.save(update_fields=["revoked_at", "revision"])
    else:
        if expired:
            # Release the partial unique index without extending an old permission.
            expired.revoked_at = expired.valid_until
            expired.save(update_fields=["revoked_at"])
        grant = PermissionGrant.objects.create(staff=target, granted_by=owner, valid_from=now,
                                                valid_until=intent.until, **same_scope(source))
    target.access_version += 1
    target.save(update_fields=["access_version"])
    StaffSession.objects.filter(staff=target, revoked_at=None).update(revoked_at=now)
    StaffChallenge.objects.filter(staff=target).delete()
    GrantAudit.objects.create(
        actor=owner.public_id, recipient=target.account.public_id, grant_ref=grant.pk,
        source_ref=source.pk, capability=grant.capability, scope_type=grant.scope_type,
        scope_ref=grant.occurrence_id or grant.event_id, until=intent.until, reason=intent.reason,
        revoked=bool(existing))
    session.revoked_at = now
    session.save(update_fields=["revoked_at"])
    return StaffSession.objects.create(
        staff=session.staff, auth_version=session.auth_version, access_version=session.access_version,
        issued_at=session.issued_at, expires_at=session.expires_at, last_activity_at=now,
        mfa_verified_at=now, method="webauthn").pk
