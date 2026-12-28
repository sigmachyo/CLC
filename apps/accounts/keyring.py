"""Add a proven new passkey or revoke a lost one using another existing factor."""
import json
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      UserVerificationRequirement)

from .mfa import audit, current_grants
from .models import Account, PasskeyIntent, StaffAccess, StaffPasskey, StaffSession
from .passkeys import verify_assertion
from .policy import valid_session
from .staff import protected, session_id, SESSION, PROOF
from .staff_recovery import invalidate, notify
from .verification import _require_sandbox, _take_bucket, _digest

UV = UserVerificationRequirement.REQUIRED
LIMIT = 5


def authorized(key, now):
    _require_sandbox()
    session = valid_session(key, now, high_risk=True)
    if not session or session.method != "webauthn" or not current_grants(session.staff, now).exists():
        raise Http404
    return session


def active_keys(session):
    return StaffPasskey.objects.filter(staff=session.staff, revoked_at=None).order_by("pk")


def descriptors(keys):
    return [PublicKeyCredentialDescriptor(id=bytes(k.credential)) for k in keys]


def assertion(allowed):
    if not allowed:
        raise ValueError("No eligible key")
    return generate_authentication_options(rp_id=settings.STAFF_RP_ID,
                                           user_verification=UV, allow_credentials=allowed)


@transaction.atomic
def prepare(key, target):
    if not StaffSession.objects.select_for_update().filter(pk=key).first():
        return None
    now = timezone.now()
    session = authorized(key, now)
    if not _take_bucket(_digest("key-change", session.staff_id), now, 12, timedelta(minutes=15)):
        return None
    keys = list(active_keys(session)[:LIMIT + 1])
    owner = session.staff.account
    if not keys:
        return None
    if target == "add":
        if len(keys) >= LIMIT:
            return None
        options = generate_registration_options(
            rp_id=settings.STAFF_RP_ID, rp_name="kclc Staff", user_name=str(owner.public_id),
            user_id=owner.public_id.bytes, exclude_credentials=descriptors(keys),
            authenticator_selection=AuthenticatorSelectionCriteria(user_verification=UV))
        pending = PasskeyIntent(session=session, phase="create")
    else:
        selected = next((k for k in keys if str(k.pk) == target), None)
        if not selected or len(keys) < 2:
            return None
        options = assertion(descriptors(k for k in keys if k.pk != selected.pk))
        pending = PasskeyIntent(session=session, phase="revoke", target=selected)
    PasskeyIntent.objects.select_for_update().filter(session=session).delete()
    pending.expires_at = now + timedelta(seconds=90)
    pending.challenge = options.challenge
    pending.save()
    return pending, options


def verify_new(owner, pending, payload):
    common = dict(expected_rp_id=settings.STAFF_RP_ID, expected_origin=settings.STAFF_ORIGIN,
                  require_user_verification=True, expected_challenge=bytes(pending.challenge))
    if pending.phase == "create":
        result = verify_registration_response(credential=payload, **common)
        if not 1 <= len(result.credential_id) <= 1023:
            raise ValueError
        pending.credential = result.credential_id
        pending.public_key = result.credential_public_key
        pending.counter = result.sign_count
        pending.phase = "prove"
        return assertion([PublicKeyCredentialDescriptor(id=result.credential_id)])
    credential = parse_authentication_credential_json(payload)
    if (credential.raw_id != bytes(pending.credential)
            or credential.response.user_handle not in (None, owner.public_id.bytes)):
        raise ValueError
    result = verify_authentication_response(
        credential=credential, credential_public_key=bytes(pending.public_key),
        credential_current_sign_count=pending.counter, **common)
    pending.counter = result.new_sign_count
    pending.phase = "approve"
    return assertion(descriptors(active_keys(pending.session)[:LIMIT]))


@transaction.atomic
def advance(key, payload):
    _require_sandbox()
    owner_id = StaffSession.objects.filter(pk=key).values_list("staff__account_id", flat=True).first()
    if not owner_id:
        return None
    owner = Account.objects.select_for_update().get(pk=owner_id)
    staff = StaffAccess.objects.select_for_update().get(account=owner)
    if not StaffSession.objects.select_for_update().filter(pk=key).first():
        return None
    now = timezone.now()
    session = authorized(key, now)
    pending = PasskeyIntent.objects.select_for_update().filter(session=session).first()
    if not pending or pending.expires_at <= now:
        return None
    try:
        if not isinstance(payload, str) or len(payload) > 32768:
            raise ValueError
        if pending.phase in ("create", "prove"):
            options = verify_new(owner, pending, payload)
            pending.challenge = options.challenge
            pending.expires_at = now + timedelta(seconds=90)
            pending.save()
            return pending, options
        verify_assertion(owner, staff, payload, pending.challenge, exclude=pending.target_id)
        if pending.phase == "revoke":
            if not active_keys(session).filter(pk=pending.target_id).update(revoked_at=now):
                raise ValueError
            action = "staff.key.revoke"
        elif pending.phase == "approve" and active_keys(session).count() < LIMIT:
            with transaction.atomic():
                StaffPasskey.objects.create(staff=staff, credential=pending.credential,
                                            public_key=pending.public_key, counter=pending.counter)
            action = "staff.key.add"
        else:
            raise ValueError
    except (WebAuthnException, ValueError, TypeError, KeyError, IndexError, AttributeError,
            IntegrityError, StaffPasskey.DoesNotExist):
        pending.delete()
        audit(owner, "staff.key.denied")
        return None
    pending.delete()
    invalidate(staff, now)
    notify(owner, action)
    return True


@protected
@require_GET
def listing(request):
    session = authorized(session_id(request), timezone.now())
    keys = list(active_keys(session).values("pk", "created_at")[:LIMIT])
    return render(request, "accounts/keys.html", {"keys": keys, "add": len(keys) < LIMIT})


def result_page(request, result):
    if result is True:
        response = render(request, "accounts/key_step.html", {"done": True})
        response.delete_cookie(SESSION)
        response.delete_cookie(PROOF)
        return response
    if not result:
        return render(request, "accounts/key_step.html", status=403)
    pending, options = result
    return render(request, "accounts/key_step.html", {
        "phase": pending.phase, "target": pending.target_id, "options": json.loads(options_to_json(options))})


@protected
@require_POST
def start(request):
    return result_page(request, prepare(session_id(request), request.POST.get("key")))


@protected
@require_POST
@sensitive_post_parameters()
def confirm(request):
    return result_page(request, advance(session_id(request), request.POST.get("credential")))
