"""Authenticated checkout uses a current verified identity. Guest proofs remain independent."""
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Account
from apps.accounts.verification import _digest, _take_bucket
from .models import GuestProof
from .services import available, guard, owner


def identity(account, *, lock):
    if not account or not account.is_authenticated:
        raise PermissionDenied
    rows = Account.objects.filter(pk=account.pk, auth_version=account.auth_version, is_active=True)
    actor = (rows.select_for_update() if lock else rows).first()
    if not actor:
        raise PermissionDenied
    emails = actor.emails.filter(verified_at__isnull=False)
    email = (emails.select_for_update() if lock else emails).first()
    if not email or not email.email.endswith("@example.invalid"):
        raise PermissionDenied
    return email


def check_owner(proof, account, *, lock=False):
    if proof.account_id is None:
        return
    if not account or proof.account_id != account.pk or proof.auth_version != account.auth_version:
        raise PermissionDenied
    current = identity(account, lock=lock)
    if not proof.used_at and (current.email != proof.email or current.verified_at != proof.verified_at):
        raise PermissionDenied


@transaction.atomic
def begin(admission, browser, account, quantity):
    guard()
    email = identity(account, lock=True)
    if not available(admission, quantity, paid=admission.occurrence.event.registration_mode=="paid"):
        raise ValidationError("Запись закрыта или недостаточно мест.")
    now = timezone.now()
    if not _take_bucket(_digest("account-checkout",account.public_id),now,10,timedelta(minutes=1)):
        raise ValidationError("Слишком много попыток. Повторите через минуту.")
    return GuestProof.objects.create(admission=admission,generation=admission.generation,
        occurrence_revision=admission.occurrence.revision,owner_digest=owner(browser),
        account=account,auth_version=account.auth_version,email=email.email,quantity=quantity,
        verified_at=email.verified_at,verifier="",expires_at=now+timedelta(minutes=20))
