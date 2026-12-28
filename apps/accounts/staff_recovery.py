"""Limited replacement of TOTP. No staff session is issued by these operations."""
import secrets
from datetime import timedelta

import pyotp
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.core.notices import enqueue
from .devices import check_factor
from .mfa import audit, budget, current_grants
from .models import (Account, FactorReplacement, StaffAccess, StaffChallenge,
                     StaffFactor, StaffRecoveryCode, StaffSession)
from .policy import HIGH_RISK, valid_session
from .verification import _digest, _require_sandbox, normalize_email, password_account


def eligible(staff, now):
    if not staff or staff.status != "active" or staff.factor_type != "totp":
        return False
    return (current_grants(staff, now).exists() and
            not staff.grants.filter(capability__in=HIGH_RISK, revoked_at=None).exists())


def notify(owner, action):
    contact = owner.emails.get(verified_at__isnull=False)
    enqueue(audit(owner, action), contact)


def invalidate(staff, now):
    staff.access_version += 1
    staff.save(update_fields=["access_version"])
    StaffSession.objects.filter(staff=staff, revoked_at=None).update(revoked_at=now)
    StaffChallenge.objects.filter(staff=staff).delete()
    FactorReplacement.objects.filter(staff=staff).delete()


def revoke_codes(staff, now):
    StaffRecoveryCode.objects.filter(staff=staff, used_at=None, revoked_at=None).update(revoked_at=now)


def verifier(staff, code):
    return _digest("staff-backup", staff.pk, code)


@transaction.atomic
def manage_codes(key, action, otp):
    _require_sandbox()
    owner_id = StaffSession.objects.filter(pk=key).values_list("staff__account_id", flat=True).first()
    if not owner_id or action not in ("generate", "revoke"):
        return None
    owner = Account.objects.select_for_update().get(pk=owner_id)
    staff = StaffAccess.objects.select_for_update().get(account=owner)
    if not StaffSession.objects.select_for_update().filter(pk=key).first():
        return None
    now = timezone.now()
    session = valid_session(key, now, high_risk=True)
    if not session or not eligible(staff, now):
        return None
    if not check_factor(session, None, otp, now):
        audit(owner, "staff.codes.denied")
        return None
    revoke_codes(staff, now)
    codes = []
    if action == "generate":
        codes = [secrets.token_urlsafe(24) for _ in range(10)]
        StaffRecoveryCode.objects.bulk_create([
            StaffRecoveryCode(staff=staff, verifier=verifier(staff, value),
                              expires_at=now + timedelta(days=90)) for value in codes])
    invalidate(staff, now)
    notify(owner, "staff.codes." + action)
    return codes


def begin(address, password, code, peer):
    _require_sandbox()
    address = normalize_email(address)
    if not budget(address, peer):
        return None
    checked = password_account(address, password)
    if not checked or not isinstance(code, str) or len(code) != 32:
        return None
    with transaction.atomic():
        owner = Account.objects.select_for_update().filter(
            pk=checked.pk, password=checked.password, is_active=True).first()
        if not owner or not owner.emails.filter(email__iexact=address, verified_at__isnull=False).exists():
            return None
        staff = StaffAccess.objects.select_for_update().filter(account=owner).first()
        now = timezone.now()
        if not eligible(staff, now):
            return None
        proof = StaffRecoveryCode.objects.select_for_update().filter(
            staff=staff, verifier=verifier(staff, code), used_at=None,
            revoked_at=None, expires_at__gt=now).first()
        if not proof:
            audit(owner, "staff.recovery.denied")
            return None
        proof.used_at = now
        proof.save(update_fields=["used_at"])
        invalidate(staff, now)
        # Keep active status with no usable factor. Ordinary enrollment requires pending.
        StaffFactor.objects.filter(staff=staff).delete()
        token = secrets.token_urlsafe(32)
        secret = pyotp.random_base32()
        FactorReplacement.objects.create(
            staff=staff, digest=_digest("replace-totp", token), auth_version=owner.auth_version,
            access_version=staff.access_version, expires_at=now + timedelta(minutes=5),
            ciphertext=Fernet(settings.STAFF_FACTOR_KEY).encrypt(secret.encode()))
        notify(owner, "staff.recovery.started")
        return token, secret


@transaction.atomic
def finish(token, code):
    _require_sandbox()
    digest = _digest("replace-totp", token)
    owner_id = FactorReplacement.objects.filter(digest=digest).values_list("staff__account_id", flat=True).first()
    if not owner_id:
        return False
    owner = Account.objects.select_for_update().filter(pk=owner_id, is_active=True).first()
    if not owner or not owner.emails.filter(verified_at__isnull=False).exists():
        return False
    staff = StaffAccess.objects.select_for_update().filter(account=owner).first()
    pending = FactorReplacement.objects.select_for_update().filter(digest=digest, staff=staff).first()
    now = timezone.now()
    if (not pending or pending.expires_at <= now or not eligible(staff, now)
            or owner.auth_version != pending.auth_version or staff.access_version != pending.access_version):
        return False
    try:
        secret = Fernet(settings.STAFF_FACTOR_KEY).decrypt(bytes(pending.ciphertext)).decode()
    except InvalidToken:
        return False
    otp = pyotp.TOTP(secret)
    if not isinstance(code, str) or not otp.verify(code, for_time=now):
        pending.failures += 1
        if pending.failures >= 5:
            pending.delete()
        else:
            pending.save(update_fields=["failures"])
        audit(owner, "staff.recovery.denied")
        return False
    StaffFactor.objects.create(staff=staff, ciphertext=pending.ciphertext, confirmed_at=now,
                               last_step=int(now.timestamp()) // otp.interval)
    invalidate(staff, now)
    revoke_codes(staff, now)
    notify(owner, "staff.recovery.completed")
    return True
