"""Manage own administrative sessions without exposing session cookies in markup."""
import json
import secrets
from datetime import timedelta

from cryptography.fernet import Fernet, InvalidToken
import pyotp
from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.middleware.csrf import rotate_token
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_GET
from webauthn import options_to_json
from webauthn.helpers.exceptions import WebAuthnException

from .mfa import audit, current_grants
from .models import (Account, SessionIntent, StaffAccess, StaffChallenge,
                     StaffFactor, StaffPasskey, StaffSession)
from .passkeys import assertion_options, verify_assertion
from .policy import valid_session
from .staff import FactorForm, SESSION, PROOF, protected, cookie, session_id
from .verification import _digest, _take_bucket, _require_sandbox


def current(key, now):
    session = valid_session(key, now)
    if not session or not current_grants(session.staff, now).exists():
        raise Http404
    return session


def active(session, now):
    return StaffSession.objects.filter(
        staff=session.staff, auth_version=session.auth_version, access_version=session.access_version,
        method=session.method, revoked_at=None, expires_at__gt=now, issued_at__lte=now,
        issued_at__gt=now - timedelta(hours=8), last_activity_at__gt=now - timedelta(minutes=30)
    ).order_by("-issued_at", "pk")


def selector(session, target):
    return _digest("own-device", session.pk, target.pk)


@protected
@require_GET
def listing(request):
    now = timezone.now()
    session = current(session_id(request), now)
    others = list(active(session, now).exclude(pk=session.pk)[:51])
    rows = [{"started": row.issued_at, "last": row.last_activity_at,
             "selector": selector(session, row)} for row in others[:50]]
    return render(request, "accounts/devices.html", {
        "started": session.issued_at, "last": session.last_activity_at,
        "deadline": min(session.expires_at, session.last_activity_at + timedelta(minutes=30)),
        "rows": rows, "limited": len(others) > 50})


@protected
@require_POST
@transaction.atomic
def review(request):
    now = timezone.now()
    session = current(session_id(request), now)
    selected = request.POST.get("device")
    target = None
    if selected != "all":
        target = next((row for row in active(session, now).exclude(pk=session.pk)[:50]
                       if selector(session, row) == selected), None)
        if not target:
            raise Http404
    options = assertion_options(session.staff) if session.method == "webauthn" else None
    if not options and session.method != "totp":
        raise Http404
    intent, _ = SessionIntent.objects.update_or_create(session=session, defaults={
        "all_sessions": target is None, "target": target,
        "challenge": options.challenge if options else secrets.token_bytes(32),
        "expires_at": now + timedelta(seconds=90)})
    return render(request, "accounts/device_review.html", {
        "started": target.issued_at if target else None, "form": FactorForm(),
        "operation": _digest("close-device", bytes(intent.challenge).hex()),
        "options": json.loads(options_to_json(options)) if options else None})


def check_factor(session, intent, payload, now):
    owner = session.staff.account
    if session.method == "webauthn":
        try:
            if not isinstance(payload, str) or len(payload) > 32768:
                return False
            verify_assertion(owner, session.staff, payload, intent.challenge)
            return True
        except (WebAuthnException, ValueError, TypeError, KeyError, IndexError, AttributeError,
                StaffPasskey.DoesNotExist):
            return False
    if not _take_bucket(_digest("close-totp", owner.public_id), now, 5, timedelta(minutes=15)):
        return False
    factor = StaffFactor.objects.select_for_update().filter(staff=session.staff).first()
    if not factor or not FactorForm({"code": payload}).is_valid():
        return False
    try:
        secret = Fernet(settings.STAFF_FACTOR_KEY).decrypt(bytes(factor.ciphertext)).decode()
    except InvalidToken:
        return False
    otp = pyotp.TOTP(secret)
    step = int(now.timestamp()) // otp.interval
    if step <= factor.last_step or not otp.verify(payload.strip(), for_time=now):
        return False
    factor.last_step = step
    factor.save(update_fields=["last_step"])
    return True


@transaction.atomic
def close(key, operation, payload):
    _require_sandbox()
    owner_id = StaffSession.objects.filter(pk=key).values_list("staff__account_id", flat=True).first()
    if not owner_id:
        return False
    Account.objects.select_for_update().get(pk=owner_id)
    StaffAccess.objects.select_for_update().get(account_id=owner_id)
    if not StaffSession.objects.select_for_update().filter(pk=key).first():
        return False
    now = timezone.now()
    session = current(key, now)
    intent = SessionIntent.objects.select_for_update().filter(session=session).first()
    if (not intent or intent.expires_at <= now or
            operation != _digest("close-device", bytes(intent.challenge).hex())):
        return False
    intent.delete()
    targets = StaffSession.objects.filter(staff=session.staff, revoked_at=None)
    if not intent.all_sessions:
        targets = targets.filter(pk=intent.target_id).exclude(pk=session.pk)
        if not targets.exists():
            return False
    if not check_factor(session, intent, payload, now):
        audit(session.staff.account, "staff.session.denied")
        return False
    targets.update(revoked_at=now)
    audit(session.staff.account, "staff.session.all" if intent.all_sessions else "staff.session.revoke")
    if intent.all_sessions:
        StaffChallenge.objects.filter(staff=session.staff).delete()
        return True
    session.revoked_at = now
    session.save(update_fields=["revoked_at"])
    return StaffSession.objects.create(
        staff=session.staff, auth_version=session.auth_version, access_version=session.access_version,
        issued_at=session.issued_at, expires_at=session.expires_at, last_activity_at=now,
        mfa_verified_at=now, method=session.method).pk


@protected
@sensitive_post_parameters()
@require_POST
def confirm(request):
    result = close(session_id(request), request.POST.get("operation"),
                   request.POST.get("credential") or request.POST.get("code"))
    if not result:
        return render(request, "accounts/device_review.html", {"failed": True}, status=403)
    rotate_token(request)
    if result is True:
        response = redirect("staff_login")
        response.delete_cookie(SESSION)
        response.delete_cookie(PROOF)
        return response
    return cookie(redirect("staff_devices"), SESSION, result, 28800)
