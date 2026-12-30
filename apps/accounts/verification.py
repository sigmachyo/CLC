"""Sandbox email signup proof (no real provider).
All callers must carry an unguessable server-side flow ID; never accept it
directly from an untrusted request body. Delivery is intentionally locmem only.
"""
import hashlib
import hmac
import secrets
from datetime import timedelta
from uuid import uuid4, UUID
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError, PermissionDenied
from apps.core.otp import queue
from django.core.validators import validate_email
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from .models import Account, EmailIdentity, ProofRateBucket, VerificationChallenge, ResetProof

def _require_sandbox():
    if not settings.ENABLE_LOCAL_AUTH_SANDBOX or settings.EMAIL_BACKEND != "django.core.mail.backends.locmem.EmailBackend":
        raise PermissionDenied("Email proof sandbox disabled.")
    if len(settings.VERIFICATION_HMAC_KEY) < 32 or settings.VERIFICATION_HMAC_KEY == settings.SECRET_KEY:
        raise PermissionDenied("Separate verification key required.")

def _digest(*parts):
    return hmac.new(settings.VERIFICATION_HMAC_KEY.encode(),
                    "\x1f".join(str(p) for p in parts).encode(), hashlib.sha256).hexdigest()

def normalize_email(email):
    if not isinstance(email,str):
        raise ValidationError("Некорректный адрес.")
    email = email.strip().lower()
    if not email.isascii() or len(email)>254:
        raise ValidationError("Некорректный адрес.")
    validate_email(email)
    return email  # preserve dots and plus aliases

def _flow_digest(flow_id):
    if not isinstance(flow_id, UUID):
        raise ValidationError("Invalid signup flow.")
    return _digest("signup-flow",flow_id)

def _take_bucket(key, now, limit, period):
    if connection.vendor == "mysql":
        # Upsert takes an exclusive lock if another request created this bucket.
        ProofRateBucket.objects.bulk_create(
            [ProofRateBucket(key=key, window_start=now)],
            update_conflicts=True,
            update_fields=["key"],
        )
    else:
        ProofRateBucket.objects.get_or_create(key=key, defaults={"window_start": now})
    row = ProofRateBucket.objects.select_for_update().get(key=key)
    if row.window_start + period <= now:
        row.window_start, row.count = now, 0
    if row.count >= limit:
        return False
    row.count += 1
    row.save(update_fields=["window_start","count"])
    return True

@transaction.atomic
def issue_signup(email, *, flow_id):
    _require_sandbox()
    email = normalize_email(email)
    flow = _flow_digest(flow_id)
    now = timezone.now()
    # Lock acquisition order always global -> target -> flow.
    if not _take_bucket(_digest("rate","global"),now,30,timedelta(minutes=1)):
        return None
    if not _take_bucket(_digest("rate","email",email),now,5,timedelta(hours=1)):
        return None
    if not _take_bucket(_digest("rate","flow",flow),now,1,timedelta(minutes=1)):
        return None
    # Resend in one flow revokes previous proof. A different flow is independent.
    VerificationChallenge.objects.filter(flow_digest=flow,consumed_at__isnull=True,
        revoked_at__isnull=True).update(revoked_at=now,verifier="")
    challenge_id = uuid4()
    code = f"{secrets.randbelow(1000000):06d}"
    challenge = VerificationChallenge.objects.create(id=challenge_id,email=email,flow_digest=flow,
        verifier=_digest("signup-code",challenge_id,flow,code),expires_at=now+timedelta(minutes=10))
    queue(challenge, code)
    return challenge_id

@transaction.atomic
def verify_signup(challenge_id, *, flow_id, code):
    _require_sandbox()
    flow = _flow_digest(flow_id)
    now = timezone.now()
    challenge = VerificationChallenge.objects.select_for_update().filter(
        pk=challenge_id,flow_digest=flow,revoked_at__isnull=True,consumed_at__isnull=True,
        verified_at__isnull=True,expires_at__gt=now,attempts__lt=5).first()
    if not challenge:
        return False
    candidate = str(code) if isinstance(code,str) and len(code)==6 and code.isascii() and code.isdigit() else ""
    if not hmac.compare_digest(challenge.verifier,_digest("signup-code",challenge.id,flow,candidate)):
        challenge.attempts += 1
        if challenge.attempts >= 5:
            challenge.revoked_at, challenge.verifier = now, ""
        challenge.save(update_fields=["attempts","revoked_at","verifier"])
        return False
    challenge.verified_at, challenge.verifier = now, ""
    challenge.save(update_fields=["verified_at","verifier"])
    return True

def complete_signup(challenge_id, *, flow_id, password):
    _require_sandbox()
    if not isinstance(password,str) or not 15 <= len(password) <= 128:
        raise ValidationError("Длина пароля: от 15 до 128 символов.")
    # Validate outside lock; repeat user-specific checks before write.
    validate_password(password)
    flow = _flow_digest(flow_id)
    # Check verified proof before computing an expensive hash; authoritative
    # challenge validity is then rechecked under lock.
    if not VerificationChallenge.objects.filter(pk=challenge_id,flow_digest=flow,
            verified_at__isnull=False,revoked_at__isnull=True,consumed_at__isnull=True,
            expires_at__gt=timezone.now()).exists():
        return None
    from django.contrib.auth.hashers import make_password
    encoded_password = make_password(password)
    try:
        with transaction.atomic():
            now = timezone.now()
            challenge = VerificationChallenge.objects.select_for_update().filter(
                pk=challenge_id,flow_digest=flow,verified_at__isnull=False,
                revoked_at__isnull=True,consumed_at__isnull=True,expires_at__gt=now).first()
            if not challenge:
                return None
            if EmailIdentity.objects.filter(email__iexact=challenge.email,verified_at__isnull=False).exists():
                challenge.consumed_at=now
                challenge.email=""
                challenge.save(update_fields=["consumed_at","email"])
                return None
            account = Account(is_active=True,password=encoded_password)
            account.save()
            EmailIdentity.objects.create(account=account,email=challenge.email,verified_at=now)
            challenge.consumed_at,challenge.email=now,""
            challenge.save(update_fields=["consumed_at","email"])
            return account
    except IntegrityError:
        # A concurrent verified owner won the uniqueness race. Do not merge accounts.
        return None

@transaction.atomic
def take_login_budget(email):
    """Count attempts in PostgreSQL before an expensive password hash."""
    _require_sandbox()
    now = timezone.now()
    try: normalized = normalize_email(email)
    except ValidationError: normalized = "invalid"
    if not _take_bucket(_digest("login-rate","global"),now,30,timedelta(minutes=1)):
        return False
    return _take_bucket(_digest("login-rate","target",normalized),now,5,timedelta(minutes=15))

def password_account(email, password):
    """Explicit local sandbox only. Real provider/production remain disabled."""
    _require_sandbox()
    try:
        email = normalize_email(email)
    except ValidationError:
        email = None
    if not isinstance(password,str) or len(password)>128:
        return None
    identity = EmailIdentity.objects.select_related("account").filter(
        email__iexact=email,verified_at__isnull=False,account__is_active=True).first() if email else None
    if identity and identity.account.has_usable_password():
        return identity.account if identity.account.check_password(password) else None
    # Equivalent-cost hash reduces straightforward lookup timing leakage.
    from django.contrib.auth.hashers import make_password
    make_password(password)
    return None

def cleanup_expired_proofs(*, now=None, limit=200):
    now=now or timezone.now()
    if not 1<=limit<=500: raise ValueError("Invalid cleanup batch.")
    cutoff=now-timedelta(hours=24)
    expired=list(VerificationChallenge.objects.filter(expires_at__lt=now).order_by("expires_at").values_list("pk",flat=True)[:limit])
    if expired:
        VerificationChallenge.objects.filter(pk__in=expired,expires_at__lt=now).delete()
    keys=list(ProofRateBucket.objects.filter(window_start__lt=cutoff).order_by("window_start").values_list("pk",flat=True)[:limit])
    if keys:
        ProofRateBucket.objects.filter(pk__in=keys,window_start__lt=cutoff).delete()
    resets = list(ResetProof.objects.filter(expires_at__lte=now).order_by("expires_at").values_list("pk", flat=True)[:limit])
    ResetProof.objects.filter(pk__in=resets).delete()
    from .models import SocialFlow
    social = list(SocialFlow.objects.filter(expires_at__lte=now).order_by("expires_at").values_list("pk", flat=True)[:limit])
    SocialFlow.objects.filter(pk__in=social).delete()
    return len(expired)+len(keys)+len(resets)+len(social)
