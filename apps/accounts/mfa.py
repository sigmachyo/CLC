"""Isolated staff authentication. Lock order: account, appointment, challenge, factor."""
import secrets
from datetime import timedelta

import pyotp
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Account, SecurityEvent, StaffAccess, StaffChallenge, StaffFactor, StaffSession
from .verification import _digest, _require_sandbox, _take_bucket, normalize_email, password_account


def audit(account, action):
    return SecurityEvent.objects.create(subject=account.public_id, action=action)


def current_grants(staff, now):
    return staff.grants.filter(revoked_at=None, valid_from__lte=now).filter(
        Q(valid_until=None) | Q(valid_until__gt=now))


@transaction.atomic
def budget(address, peer):
    now = timezone.now()
    for scope, key, limit in (("site", "", 100), ("peer", peer, 20), ("email", address, 5)):
        if not _take_bucket(_digest("staff", scope, key), now, limit, timedelta(minutes=15)):
            return False
    return True


def begin(address, password, peer):
    _require_sandbox()
    address = normalize_email(address)
    if not budget(address, peer):
        return None
    checked = password_account(address, password)
    if not checked:
        return None
    with transaction.atomic():
        owner = Account.objects.select_for_update().filter(
            pk=checked.pk, password=checked.password, is_active=True).first()
        if not owner or not owner.emails.filter(email__iexact=address, verified_at__isnull=False).exists():
            return None
        staff = StaffAccess.objects.select_for_update().filter(account=owner).first()
        now = timezone.now()
        if not staff or not current_grants(staff, now).exists():
            return None
        setup = staff.status == "pending"
        if staff.status not in ("pending", "active"):
            return None
        if staff.factor_type == "webauthn":
            from .passkeys import issue
            return issue(owner, staff, now)
        if staff.factor_type != "totp" or StaffFactor.objects.filter(staff=staff).exists() == setup:
            return None
        token = secrets.token_urlsafe(32)
        secret = pyotp.random_base32() if setup else ""
        encrypted = Fernet(settings.STAFF_FACTOR_KEY).encrypt(secret.encode()) if setup else b""
        StaffChallenge.objects.create(
            staff=staff, digest=_digest("staff-challenge", token), enrollment=encrypted,
            auth_version=owner.auth_version, access_version=staff.access_version,
            expires_at=now + timedelta(minutes=5))
        audit(owner, "staff.setup.start" if setup else "staff.primary")
        return token, secret


@transaction.atomic
def locked_challenge(token):
    _require_sandbox()
    digest = _digest("staff-challenge", token)
    owner_id = StaffChallenge.objects.filter(pk=digest).values_list("staff__account_id", flat=True).first()
    if not owner_id:
        return None
    owner = Account.objects.select_for_update().filter(pk=owner_id, is_active=True).first()
    if not owner or not owner.emails.filter(verified_at__isnull=False).exists():
        return None
    staff = StaffAccess.objects.select_for_update().filter(account=owner).first()
    challenge = StaffChallenge.objects.select_for_update().filter(pk=digest, staff=staff).first()
    now = timezone.now()
    if (not challenge or challenge.expires_at <= now or challenge.auth_version != owner.auth_version
            or challenge.access_version != staff.access_version or not current_grants(staff, now).exists()):
        return None
    return owner, staff, challenge, now


@transaction.atomic
def confirm(token, code):
    state = locked_challenge(token)
    if not state:
        return None
    owner, staff, challenge, now = state
    if staff.factor_type != "totp" or challenge.web_challenge is not None:
        return None
    setup = bool(challenge.enrollment)
    factor = StaffFactor.objects.select_for_update().filter(staff=staff).first()
    if (setup and (factor or staff.status != "pending")) or (
            not setup and (not factor or staff.status != "active")):
        return None
    try:
        encrypted = challenge.enrollment if setup else factor.ciphertext
        secret = Fernet(settings.STAFF_FACTOR_KEY).decrypt(bytes(encrypted)).decode()
    except InvalidToken:
        audit(owner, "staff.factor.unavailable")
        return None
    otp = pyotp.TOTP(secret)
    step = int(now.timestamp()) // otp.interval
    if not otp.verify(code, for_time=now) or (factor and step <= factor.last_step):
        challenge.failures += 1
        if challenge.failures >= 5:
            challenge.delete()
        else:
            challenge.save(update_fields=["failures"])
        audit(owner, "staff.mfa.denied")
        return None
    if setup:
        StaffFactor.objects.create(staff=staff, ciphertext=encrypted, last_step=step, confirmed_at=now)
        staff.status = "active"
        staff.access_version += 1
        staff.save(update_fields=["status", "access_version"])
        audit(owner, "staff.factor.enrolled")
    else:
        factor.last_step = step
        factor.save(update_fields=["last_step"])
    return open_session(owner, staff, now)


def open_session(owner, staff, now):
    StaffChallenge.objects.filter(staff=staff).delete()
    session = StaffSession.objects.create(
        staff=staff, method=staff.factor_type, auth_version=owner.auth_version, access_version=staff.access_version,
        issued_at=now, mfa_verified_at=now, last_activity_at=now, expires_at=now + timedelta(hours=8))
    audit(owner, "staff.login")
    return session.pk
