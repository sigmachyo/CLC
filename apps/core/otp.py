"""One short-lived encrypted payload per proof. Only Django's local test mailbox."""
import base64
import hmac
from datetime import timedelta

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import Job


def cipher():
    key = hmac.digest(settings.VERIFICATION_HMAC_KEY.encode(), b"kclc/sandbox/mail/v1", "sha256")
    return Fernet(base64.urlsafe_b64encode(key))


def queue(proof, code):
    from apps.accounts.verification import _require_sandbox
    _require_sandbox()
    key = f"otp:{proof._meta.label_lower}:{proof.pk}"
    job = Job.objects.create(kind=Job.Kind.OTP, idempotency_key=key,
        encrypted_code=cipher().encrypt(f"{key}:{code}".encode()), priority=0,
        available_at=timezone.now(), expires_at=proof.expires_at)
    transaction.on_commit(lambda: immediate(job.pk), robust=True)


def immediate(pk):
    from .jobs import claim_specific
    claim = claim_specific(pk)
    if claim:
        deliver(claim)


def message(key, code, now):
    from apps.accounts.models import VerificationChallenge, ResetProof
    from apps.accounts.recovery import binding, eligible
    from apps.accounts.verification import _digest
    from apps.registration.models import GuestProof, Recovery
    _, kind, pk = key.split(":")
    if kind == "accounts.resetproof":
        proof = ResetProof.objects.select_related("identity__account").filter(
            pk=pk, expires_at__gt=now, identity__isnull=False).first()
        if proof and eligible(proof.identity.account) and hmac.compare_digest(
                binding(proof.identity, proof.identity.account), proof.binding
        ) and hmac.compare_digest(proof.verifier, _digest("reset-code", proof.pk, code)):
            return ("Восстановление пароля", f"Код: {code}. Действует 10 минут. Никому не сообщайте код.",
                    proof.identity.email)
        return None
    if kind == "accounts.verificationchallenge":
        proof = VerificationChallenge.objects.filter(pk=pk, expires_at__gt=now, attempts__lt=5,
            revoked_at=None, consumed_at=None, verified_at=None).first()
        if proof and hmac.compare_digest(proof.verifier, _digest("signup-code", proof.pk, proof.flow_digest, code)):
            return "Код подтверждения", f"Код: {code}", proof.email
        return None
    if not settings.ENABLE_REGISTRATION_SANDBOX:
        return None
    if kind == "registration.guestproof":
        model, purpose = GuestProof, "guest-code"
        title, body = "Подтверждение тестовой записи", f"Код для одной операции {code}"
    elif kind == "registration.recovery":
        model, purpose = Recovery, "guest-recovery"
        title, body = "Поиск тестовых билетов", f"Код подтверждения почты {code}"
    else:
        return None
    proof = model.objects.filter(pk=pk, expires_at__gt=now, failures__lt=5, verified_at=None).first()
    if proof and hmac.compare_digest(proof.verifier, _digest(purpose, proof.pk, proof.owner_digest, code)):
        return title, body, proof.email


def deliver(claim):
    from apps.accounts.verification import _require_sandbox
    from .jobs import _owned
    _require_sandbox()
    job = Job.objects.get(pk=claim.job_id, kind=Job.Kind.OTP)
    now = timezone.now()
    if not _owned(job, claim, now):
        return False
    # Only one executor can cross this boundary, even with a duplicate claim.
    # An interrupted in-flight dispatch has an uncertain outcome.
    claimed = Job.objects.filter(pk=job.pk, state=Job.State.RUNNING,
        lease_generation=claim.generation).exclude(failure_code="dispatching").update(failure_code="dispatching")
    if not claimed:
        return False
    try:
        key, code = cipher().decrypt(bytes(job.encrypted_code)).decode().rsplit(":", 1)
        payload = message(key, code, now) if key == job.idempotency_key else None
    except (InvalidToken, ValueError):
        payload = None
    result = "inactive"
    if payload:
        title, body, email = payload
        if not _owned(job, claim, timezone.now()):
            return False
        try:
            sent = send_mail(title, body, "no-reply@example.invalid", [email], fail_silently=False)
            result = "accepted" if sent == 1 else "retry"
        except ConnectionRefusedError:
            result = "retry"
        except OSError:
            # Unknown acceptance cannot be retried blindly.
            result = "uncertain"
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=claim.job_id)
        now = timezone.now()
        if not _owned(job, claim, now):
            return False
        due = now + timedelta(seconds=15 * job.attempts)
        if result == "retry" and job.attempts < job.max_attempts and due < job.expires_at:
            job.state = Job.State.QUEUED
            job.available_at = due
        else:
            job.state = Job.State.DONE if result == "accepted" else Job.State.FAILED
            job.completed_at = now
            job.encrypted_code = None
        job.failure_code = "" if result == "accepted" else result
        job.lease_until = None
        job.save()
    return True

def guidance(label, pk):
    status = Job.objects.filter(kind=Job.Kind.OTP, idempotency_key=f"otp:{label}:{pk}").values_list(
        "state", flat=True).first()
    if status in (Job.State.QUEUED, Job.State.RUNNING):
        return "Отправка пока не подтверждена. Подождите минуту и проверьте почту."
    if status in (Job.State.FAILED, Job.State.EXPIRED):
        return "Отправка не подтверждена. Запросите новый код через минуту или обратитесь к организатору."
    return ""
