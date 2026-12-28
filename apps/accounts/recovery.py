"""Public password recovery. A reset never grants a session or staff access."""
import hmac
import secrets
from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import Account, EmailIdentity, ResetProof, SecurityEvent, StaffAccess
from .verification import _digest, _require_sandbox, _take_bucket, normalize_email


def binding(identity, account):
    return _digest("reset", identity.pk, identity.email, identity.verified_at,
                   account.public_id, account.auth_version, account.password)


def eligible(account):
    return (account.is_active and account.has_usable_password()
            and not StaffAccess.objects.filter(account=account).exists())


@transaction.atomic
def request_reset(address, flow, peer):
    _require_sandbox()
    address = normalize_email(address)
    now = timezone.now()
    for scope, value, limit, minutes in (
        ("global", "", 30, 1), ("peer", peer, 10, 15), ("address", address, 5, 60)
    ):
        if not _take_bucket(_digest("reset-rate", scope, value), now, limit,
                            timedelta(minutes=minutes)):
            return
    identity = EmailIdentity.objects.select_related("account").filter(
        email__iexact=address, verified_at__isnull=False).first()
    code = f"{secrets.randbelow(1000000):06d}"
    valid = identity and eligible(identity.account)
    ResetProof.objects.create(
        pk=flow, identity=identity if valid else None, binding=binding(identity, identity.account) if valid else secrets.token_hex(32),
        verifier=_digest("reset-code", flow, code), expires_at=now + timedelta(minutes=10))
    if valid:
        transaction.on_commit(lambda: send_mail(
            "Восстановление пароля", f"Код: {code}. Действует 10 минут. Никому не сообщайте код.",
            "no-reply@example.invalid", [address]))


def finish_reset(flow, code, password):
    _require_sandbox()
    if not isinstance(password, str) or not 15 <= len(password) <= 128:
        return False
    validate_password(password)
    with transaction.atomic():
        proof = ResetProof.objects.select_for_update().filter(pk=flow).first()
        if not proof or proof.expires_at <= timezone.now():
            return False
        if not hmac.compare_digest(proof.verifier, _digest("reset-code", flow, code)):
            if proof.attempts >= 4:
                proof.delete()
            else:
                proof.attempts += 1
                proof.save(update_fields=["attempts"])
            return False
        # Consume before hashing. Fail closed if the subsequent write fails.
        identity_id = proof.identity_id
        token = proof.binding
        proof.delete()
    encoded = make_password(password)
    with transaction.atomic():
        match = EmailIdentity.objects.filter(pk=identity_id,
                                             verified_at__isnull=False).first()
        if not match:
            return False
        account = Account.objects.select_for_update().get(pk=match.account_id)
        identity = EmailIdentity.objects.select_for_update().filter(pk=match.pk, account=account).first()
        if (not identity or not eligible(account) or proof.expires_at <= timezone.now()
                or not hmac.compare_digest(token, binding(identity, account))):
            return False
        account.password = encoded
        account.auth_version += 1
        account.save(update_fields=["password", "auth_version"])
        SecurityEvent.objects.create(subject=account.public_id, action="password.reset")
        return True
