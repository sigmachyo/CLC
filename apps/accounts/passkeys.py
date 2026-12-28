"""WebAuthn sandbox. A newly stored credential must sign before activation."""
import json
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from webauthn import (generate_authentication_options, generate_registration_options,
                      options_to_json, verify_authentication_response, verify_registration_response)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      UserVerificationRequirement)

from .mfa import audit, locked_challenge, open_session
from .models import StaffChallenge, StaffPasskey
from .verification import _digest


def issue(owner, staff, now):
    keys = list(StaffPasskey.objects.filter(staff=staff, revoked_at=None).order_by("pk")[:10])
    registering = not keys
    if registering and (staff.status != "pending" or StaffPasskey.objects.filter(staff=staff).exists()):
        return None
    uv = UserVerificationRequirement.REQUIRED
    if registering:
        options = generate_registration_options(
            rp_id=settings.STAFF_RP_ID, rp_name="kclc Staff", user_name=str(owner.public_id),
            user_id=owner.public_id.bytes,
            authenticator_selection=AuthenticatorSelectionCriteria(user_verification=uv))
    else:
        options = generate_authentication_options(
            rp_id=settings.STAFF_RP_ID, user_verification=uv,
            allow_credentials=[PublicKeyCredentialDescriptor(id=bytes(k.credential)) for k in keys])
    token = secrets.token_urlsafe(32)
    StaffChallenge.objects.create(
        staff=staff, digest=_digest("staff-challenge", token), enrollment=b"",
        web_challenge=options.challenge, registering=registering,
        auth_version=owner.auth_version, access_version=staff.access_version,
        expires_at=now + timedelta(seconds=90))
    audit(owner, "staff.passkey.start")
    return token, json.loads(options_to_json(options))


def verify_assertion(owner, staff, payload, challenge, *, exclude=None):
    credential = parse_authentication_credential_json(payload)
    handle = credential.response.user_handle
    if handle is not None and handle != owner.public_id.bytes:
        raise ValueError("Unexpected user")
    key = StaffPasskey.objects.select_for_update().exclude(pk=exclude).get(
        staff=staff, credential=credential.raw_id, revoked_at=None)
    result = verify_authentication_response(
        credential=credential, expected_challenge=bytes(challenge),
        expected_rp_id=settings.STAFF_RP_ID, expected_origin=settings.STAFF_ORIGIN,
        credential_public_key=bytes(key.public_key), credential_current_sign_count=key.counter,
        require_user_verification=True)
    key.counter = result.new_sign_count
    key.save(update_fields=["counter"])


@transaction.atomic
def finish(token, payload):
    state = locked_challenge(token)
    if not state:
        return None
    owner, staff, pending, now = state
    if (staff.factor_type != "webauthn" or not pending.web_challenge
            or staff.status not in ("pending", "active")):
        return None
    pending.delete()
    try:
        if not isinstance(payload, str) or len(payload) > 32768:
            raise ValueError("Invalid response size")
        if pending.registering:
            if staff.status != "pending" or StaffPasskey.objects.filter(staff=staff).exists():
                return None
            result = verify_registration_response(
                credential=payload, expected_challenge=bytes(pending.web_challenge),
                expected_rp_id=settings.STAFF_RP_ID, expected_origin=settings.STAFF_ORIGIN,
                require_user_verification=True)
            if not 1 <= len(result.credential_id) <= 1023:
                raise ValueError("Invalid credential ID")
            with transaction.atomic():
                StaffPasskey.objects.create(staff=staff, credential=result.credential_id,
                                            public_key=result.credential_public_key,
                                            counter=result.sign_count)
            audit(owner, "staff.passkey.registered")
            StaffChallenge.objects.filter(staff=staff).delete()
            return issue(owner, staff, now)
        verify_assertion(owner, staff, payload, pending.web_challenge)
    except (WebAuthnException, ValueError, TypeError, KeyError, IndexError, AttributeError,
            IntegrityError, StaffPasskey.DoesNotExist):
        audit(owner, "staff.passkey.denied")
        return None
    if staff.status == "pending":
        staff.status = "active"
        staff.access_version += 1
        staff.save(update_fields=["status", "access_version"])
    return open_session(owner, staff, now)


def assertion_options(staff):
    keys = list(StaffPasskey.objects.filter(staff=staff, revoked_at=None).order_by("pk")[:10])
    if not keys:
        return None
    return generate_authentication_options(
        rp_id=settings.STAFF_RP_ID, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=bytes(k.credential)) for k in keys])
