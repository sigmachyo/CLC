"""Social identity boundary for an isolated, in-process provider fixture only.

The adapter never contacts an issuer and is unavailable without an explicit
test fixture. No claims, provider subjects or redirect URLs are trusted from POST.
"""
import hmac
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import get_random_string

from apps.core.db import retry_mysql_deadlock

from .mfa import audit
from .models import Account, SocialFlow, SocialIdentity, StaffAccess
from .verification import _digest, _require_sandbox, _take_bucket


def enabled():
    return (settings.ENABLE_LOCAL_AUTH_SANDBOX and
            settings.EMAIL_BACKEND == "django.core.mail.backends.locmem.EmailBackend" and
            bool(getattr(settings, "SOCIAL_TEST_ISSUERS", {})))


def guard(provider):
    _require_sandbox()
    if not enabled() or provider not in SocialIdentity.Provider.values or provider not in settings.SOCIAL_TEST_ISSUERS:
        raise PermissionDenied


def synthetic_subject(provider, assertion):
    # The fixture secret is generated afresh by each test. No production issuer.
    guard(provider)
    secret, subject = settings.SOCIAL_TEST_ISSUERS[provider]
    if (len(secret) < 32 or not assertion.isascii() or not hmac.compare_digest(assertion, secret)
            or not subject.startswith("synthetic:") or len(subject) > 255):
        return None
    return subject


def valid_owner(owner):
    return owner and owner.is_active and not StaffAccess.objects.filter(account=owner).exists()


@retry_mysql_deadlock
@transaction.atomic
def begin(provider, action, browser, owner, password=""):
    guard(provider)
    now = timezone.now()
    if not _take_bucket(_digest("social-site"), now, 120, timedelta(minutes=5)):
        return None
    if not _take_bucket(_digest("social-browser", browser), now, 12, timedelta(minutes=5)):
        return None
    if action == "login":
        if owner is not None:
            raise PermissionDenied
    else:
        if action not in ("link", "unlink", "delete") or not valid_owner(owner):
            raise PermissionDenied
        if not _take_bucket(_digest("social-owner", owner.public_id), now, 5, timedelta(minutes=15)):
            return None
        if action == "delete":
            if owner.has_usable_password() or not owner.social_identities.filter(provider=provider).exists():
                raise PermissionDenied
        elif (not owner.emails.filter(verified_at__isnull=False).exists()
              or not owner.check_password(password)):
            audit(owner, "social.recheck.denied")
            return None
    state = get_random_string(48)
    SocialFlow.objects.create(state_digest=_digest("social-state", state),
        browser_digest=_digest("social-browser", browser), provider=provider, action=action,
        account=owner, auth_version=owner.auth_version if owner else None,
        expires_at=now+timedelta(minutes=5))
    return state


@transaction.atomic
def complete(provider, state, browser, owner, assertion):
    guard(provider)
    now = timezone.now()
    flow = SocialFlow.objects.select_for_update().filter(
        state_digest=_digest("social-state", state), browser_digest=_digest("social-browser", browser),
        provider=provider, consumed_at=None, expires_at__gt=now,
        account_id=owner.pk if owner else None).first()
    if not flow:
        return None
    flow.consumed_at = now
    flow.save(update_fields=["consumed_at"])
    subject = synthetic_subject(provider, assertion)
    if not subject:
        return None
    try:
        with transaction.atomic():
            if flow.action == "login":
                return _login_subject(provider, subject)
            actor = Account.objects.select_for_update().filter(
                pk=flow.account_id, auth_version=flow.auth_version, is_active=True).first()
            if not valid_owner(actor):
                return None
            linked = actor.social_identities.filter(provider=provider, subject=subject)
            if flow.action == "delete":
                if actor.has_usable_password() or not linked.exists():
                    return None
                audit(actor, "profile.delete")
                actor.delete()
                return "deleted"
            if not actor.has_usable_password() or not actor.emails.filter(verified_at__isnull=False).exists():
                return None
            if flow.action == "link":
                SocialIdentity.objects.create(account=actor, provider=provider, subject=subject)
            elif flow.action == "unlink" and linked.exists():
                linked.delete()
            else:
                return None
            actor.auth_version += 1
            actor.save(update_fields=["auth_version"])
            audit(actor, f"social.{flow.action}.{provider}")
            return actor
    except IntegrityError:
        # A concurrent link won. Never reconcile by email.
        return None


def _login_subject(provider, subject):
    found = SocialIdentity.objects.filter(provider=provider, subject=subject)
    account_id = found.values_list("account_id", flat=True).first()
    if account_id is None:
        actor = Account(is_active=True)
        actor.set_unusable_password()
        actor.save()
        SocialIdentity.objects.create(account=actor, provider=provider, subject=subject)
        audit(actor, f"social.create.{provider}")
    else:
        actor = Account.objects.select_for_update().filter(pk=account_id).first()
        if not valid_owner(actor) or not found.filter(account=actor).exists():
            return None
    audit(actor, f"social.login.{provider}")
    return actor

def choices(request):
    if (not enabled() or not request.is_secure() or
            request.META.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"}):
        return []
    if request.user.is_authenticated and StaffAccess.objects.filter(account=request.user).exists():
        return []
    linked = (set(request.user.social_identities.values_list("provider", flat=True))
              if request.user.is_authenticated else set())
    return [(value, label, value in linked) for value, label in SocialIdentity.Provider.choices
            if value in settings.SOCIAL_TEST_ISSUERS]


@transaction.atomic
def confirm_contact(owner, flow_id, challenge_id, code, provider, assertion):
    """Confirm ownership of both credentials, without granting historic order access."""
    from .models import EmailIdentity, VerificationChallenge
    from .verification import verify_signup, _flow_digest
    guard(provider)
    actor = Account.objects.select_for_update().filter(
        pk=owner.pk, auth_version=owner.auth_version, is_active=True).first()
    if not valid_owner(actor) or actor.has_usable_password() or actor.emails.exists():
        return None
    if not _take_bucket(_digest("contact-recheck", actor.public_id), timezone.now(), 6, timedelta(minutes=15)):
        return None
    subject = synthetic_subject(provider, assertion)
    if not subject or not actor.social_identities.filter(provider=provider, subject=subject).exists():
        audit(actor, "contact.recheck.denied")
        return None
    if not verify_signup(challenge_id, flow_id=flow_id, code=code):
        audit(actor, "contact.verify.denied")
        return None
    proof = VerificationChallenge.objects.get(pk=challenge_id, flow_digest=_flow_digest(flow_id))
    email = proof.email
    proof.email = ""
    proof.consumed_at = timezone.now()
    proof.save(update_fields=["email", "consumed_at"])
    if not email.endswith("@example.invalid"):
        return None
    try:
        with transaction.atomic():
            EmailIdentity.objects.create(account=actor, email=email, verified_at=proof.verified_at)
    except IntegrityError:
        audit(actor, "contact.verify.denied")
        return None
    actor.auth_version += 1
    actor.save(update_fields=["auth_version"])
    audit(actor, "contact.verify")
    return actor
