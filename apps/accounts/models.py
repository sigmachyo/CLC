"""Account, verification and scoped authorization persistence. Authentication routes are local-sandbox only."""
import uuid
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from .fields import CredentialIDField


from apps.core.constraints import conditional_key


class Account(AbstractBaseUser):
    support_blocked_at=models.DateTimeField(null=True,blank=True)

    class Meta:
        constraints=[models.CheckConstraint(condition=Q(support_blocked_at=None)|Q(is_active=False),
            name="blocked_account_inactive")]

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    first_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    is_active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    auth_version = models.PositiveBigIntegerField(default=0)
    USERNAME_FIELD = "public_id"
    objects = BaseUserManager()
class EmailIdentity(models.Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="emails")
    email = models.EmailField(max_length=254)
    verified_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(conditional_key(Q(verified_at__isnull=False), Lower("email")), name="accounts_verified_email_unique"),
            models.UniqueConstraint(conditional_key(Q(verified_at__isnull=False), models.F("account")), name="accounts_one_verified_email"),
        ]
class SocialIdentity(models.Model):
    class Provider(models.TextChoices):
        YANDEX = "yandex", "Яндекс ID"
        VK = "vk", "VK ID"
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="social_identities")
    provider = models.CharField(max_length=12, choices=Provider.choices)
    subject = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider","subject"], name="accounts_social_unique"),
            models.UniqueConstraint(fields=["account","provider"], name="accounts_link_once"),
            models.CheckConstraint(condition=Q(provider__in=["yandex","vk"]), name="accounts_social_provider"),
        ]

class VerificationChallenge(models.Model):
    """Short-lived signup proof; never stores the plaintext code."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(max_length=254)
    flow_digest = models.CharField(max_length=64)
    verifier = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    verified_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(attempts__lte=5), name="accounts_proof_max_attempts"),
        ]
        indexes = [models.Index(fields=["expires_at"], name="accounts_proof_expiry")]

class ProofRateBucket(models.Model):
    """Hashed target or global fixed-window counters; purged by maintenance."""
    key = models.CharField(max_length=64, unique=True)
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

class StaffAccess(models.Model):
    factor_type = models.CharField(max_length=12, default="totp", choices=[("totp", "TOTP"), ("webauthn", "WebAuthn")])
    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает подтверждения"
        ACTIVE = "active", "Активен"
        SUSPENDED = "suspended", "Приостановлен"
        REVOKED = "revoked", "Отозван"
    account = models.OneToOneField(Account, on_delete=models.CASCADE, related_name="staff_access")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    appointed_at = models.DateTimeField(auto_now_add=True)
    appointed_by = models.ForeignKey(Account, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    access_version = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=["pending","active","suspended","revoked"]), name="accounts_staff_state")]

# Only explicit permissions, never a business role hierarchy.
CAPABILITIES = (
    "account.support",
    "content.view","content.edit","content.publish",
    "event.view","event.manage","event.publish","event.cancel",
    "registration.view","registration.manage","registration.export",
    "checkin.scan","checkin.lookup","checkin.correct","desk.register",
    "pricing.manage","finance.view","finance.reconcile","finance.export",
    "media.library","media.manage","media.publish","prayer.moderate",
    "groups.edit","groups.manage","ministry.edit","ministry.manage","verse.edit","verse.manage","contact.edit","contact.manage","places.edit","places.manage",
    "live.view","live.configure","live.override",
    "system.status","system.configure","audit.view","access.manage",
)
DESK_CAPABILITIES = ("checkin.scan","checkin.lookup","checkin.correct","desk.register")
EVENT_CAPABILITIES = tuple(c for c in CAPABILITIES if c.startswith(("event.","registration.","finance.","pricing.")))

class PermissionGrant(models.Model):
    delegable = models.BooleanField(default=False)
    staff = models.ForeignKey(StaffAccess, on_delete=models.CASCADE, related_name="grants")
    capability = models.CharField(max_length=48, choices=[(x,x) for x in CAPABILITIES])
    scope_type = models.CharField(max_length=12, choices=[("global","Global"),("event","Event"),("occurrence","Occurrence")])
    event = models.ForeignKey("events.Event", null=True, blank=True, on_delete=models.PROTECT)
    occurrence = models.ForeignKey("events.EventOccurrence", null=True, blank=True, on_delete=models.PROTECT)
    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    granted_at = models.DateTimeField(auto_now_add=True)
    granted_by = models.ForeignKey(Account, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(capability__in=CAPABILITIES), name="accounts_grant_capability"),
            models.CheckConstraint(condition=(
                Q(scope_type="global",event__isnull=True,occurrence__isnull=True) |
                Q(scope_type="event",event__isnull=False,occurrence__isnull=True) |
                Q(scope_type="occurrence",event__isnull=True,occurrence__isnull=False)
            ), name="accounts_grant_scope"),
            models.CheckConstraint(condition=(
                Q(capability__in=DESK_CAPABILITIES,scope_type="occurrence",valid_until__isnull=False) |
                Q(capability__in=EVENT_CAPABILITIES) |
                (Q(scope_type="global") & ~Q(capability__in=DESK_CAPABILITIES+EVENT_CAPABILITIES))
            ), name="accounts_grant_scope_policy"),
            models.CheckConstraint(condition=Q(valid_until__isnull=True)|Q(valid_until__gt=models.F("valid_from")),name="accounts_grant_time"),
            models.UniqueConstraint(conditional_key(Q(revoked_at__isnull=True,scope_type="global"), models.F("staff")), "capability", name="accounts_global_grant_unique"),
            models.UniqueConstraint(conditional_key(Q(revoked_at__isnull=True,scope_type="event"), models.F("staff")), "capability", "event", name="accounts_event_grant_unique"),
            models.UniqueConstraint(conditional_key(Q(revoked_at__isnull=True,scope_type="occurrence"), models.F("staff")), "capability", "occurrence", name="accounts_occ_grant_unique"),
        ]

class StaffSession(models.Model):
    method = models.CharField(max_length=16, default="unverified")
    """Server-side metadata. Only a verified MFA flow may create sessions."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    staff = models.ForeignKey(StaffAccess, on_delete=models.CASCADE, related_name="staff_sessions")
    auth_version = models.PositiveBigIntegerField()
    access_version = models.PositiveBigIntegerField()
    issued_at = models.DateTimeField()
    mfa_verified_at = models.DateTimeField()
    last_activity_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(expires_at__gt=models.F("issued_at")),name="accounts_staff_session_time"),
            models.CheckConstraint(condition=Q(last_activity_at__gte=models.F("issued_at")),name="accounts_staff_activity_time"),
            models.CheckConstraint(condition=Q(mfa_verified_at__gte=models.F("issued_at")),name="accounts_staff_mfa_time"),
        ]


class ResetProof(models.Model):
    identity = models.ForeignKey(EmailIdentity, null=True, on_delete=models.CASCADE)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    binding = models.CharField(max_length=64)
    verifier = models.CharField(max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(attempts__lte=4), name="reset_attempt_limit"),
        ]


class SecurityEvent(models.Model):
    class Meta:
        indexes = [models.Index(fields=["-occurred_at", "-id"], name="security_time_cursor")]

    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)
    subject = models.UUIDField()
    action = models.CharField(max_length=48)


class StaffFactor(models.Model):
    staff = models.OneToOneField(StaffAccess, on_delete=models.CASCADE)
    ciphertext = models.BinaryField()
    last_step = models.PositiveBigIntegerField()
    confirmed_at = models.DateTimeField()


class StaffChallenge(models.Model):
    web_challenge = models.BinaryField(null=True)
    registering = models.BooleanField(default=False)
    digest = models.CharField(max_length=64, primary_key=True)
    staff = models.ForeignKey(StaffAccess, on_delete=models.CASCADE)
    auth_version = models.PositiveBigIntegerField()
    access_version = models.PositiveBigIntegerField()
    enrollment = models.BinaryField(blank=True)
    expires_at = models.DateTimeField(db_index=True)
    failures = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(failures__lt=5), name="staff_challenge_failures")
        ]


class StaffPasskey(models.Model):
    staff = models.ForeignKey(StaffAccess, on_delete=models.CASCADE)
    credential = CredentialIDField(unique=True, max_length=1023)
    public_key = models.BinaryField()
    counter = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(counter__lte=4294967295), name="staff_sign_counter_range")
        ]


class GrantIntent(models.Model):
    """One server-side operation per session. A new review replaces the old one."""
    session = models.OneToOneField(StaffSession, on_delete=models.CASCADE)
    target = models.ForeignKey(StaffAccess, on_delete=models.CASCADE)
    target_version = models.PositiveBigIntegerField()
    source = models.ForeignKey(PermissionGrant, on_delete=models.CASCADE, related_name="+")
    revision = models.PositiveIntegerField()
    revoke = models.ForeignKey(PermissionGrant, on_delete=models.CASCADE, null=True, related_name="+")
    until = models.DateTimeField()
    reason = models.CharField(max_length=32)
    challenge = models.BinaryField()
    expires_at = models.DateTimeField(db_index=True)


class GrantAudit(models.Model):
    actor = models.UUIDField()
    recipient = models.UUIDField()
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)
    grant_ref = models.PositiveBigIntegerField()
    source_ref = models.PositiveBigIntegerField()
    capability = models.CharField(max_length=48)
    scope_type = models.CharField(max_length=12)
    scope_ref = models.PositiveBigIntegerField(null=True)
    until = models.DateTimeField()
    reason = models.CharField(max_length=32)
    revoked = models.BooleanField()

    class Meta:
        indexes = [models.Index(fields=["-occurred_at", "-id"], name="grant_time_cursor")]
        constraints = [
            models.CheckConstraint(condition=~Q(actor=models.F("recipient")), name="grant_audit_distinct"),
            models.CheckConstraint(condition=Q(reason__in=["assignment", "shift", "change", "ended"]),
                                   name="grant_audit_reason"),
        ]


class SessionIntent(models.Model):
    session = models.OneToOneField(StaffSession, on_delete=models.CASCADE, related_name="+")
    target = models.ForeignKey(StaffSession, null=True, on_delete=models.CASCADE, related_name="+")
    all_sessions = models.BooleanField()
    challenge = models.BinaryField()
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(all_sessions=True, target=None) |
                                   Q(all_sessions=False, target__isnull=False), name="session_intent_scope")
        ]


class StaffRecoveryCode(models.Model):
    staff = models.ForeignKey(StaffAccess, on_delete=models.CASCADE)
    verifier = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    used_at = models.DateTimeField(null=True)
    revoked_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(used_at=None) | Q(revoked_at=None),
                                   name="staff_code_single_outcome"),
            models.CheckConstraint(condition=Q(expires_at__gt=models.F("created_at")),
                                   name="staff_code_deadline"),
        ]


class FactorReplacement(models.Model):
    staff = models.OneToOneField(StaffAccess, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64, unique=True)
    auth_version = models.PositiveBigIntegerField()
    access_version = models.PositiveBigIntegerField()
    ciphertext = models.BinaryField()
    expires_at = models.DateTimeField(db_index=True)
    failures = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(failures__lt=5), name="factor_replacement_limit")
        ]


class PasskeyIntent(models.Model):
    session = models.OneToOneField(StaffSession, on_delete=models.CASCADE)
    target = models.ForeignKey(StaffPasskey, null=True, on_delete=models.CASCADE)
    phase = models.CharField(max_length=12)
    challenge = models.BinaryField()
    expires_at = models.DateTimeField(db_index=True)
    credential = models.BinaryField(null=True, max_length=1023)
    public_key = models.BinaryField(null=True)
    counter = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(
                Q(phase="create", target=None, credential=None, public_key=None) |
                Q(phase__in=["prove", "approve"], target=None, credential__isnull=False,
                  public_key__isnull=False) |
                Q(phase="revoke", target__isnull=False, credential=None, public_key=None)
            ), name="staff_key_intent_phase"),
        ]


class SupportAudit(models.Model):
    id=models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    actor=models.UUIDField()
    subject=models.UUIDField(null=True)
    action=models.CharField(max_length=8)
    reason=models.CharField(max_length=8)
    created_at=models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["-created_at", "-id"], name="support_recent"),
            models.Index(fields=["actor", "-created_at", "-id"], name="support_by_actor"),
        ]
        constraints=[
            models.CheckConstraint(condition=Q(action="lookup",reason__in=["security","help"]) |
                Q(action__in=["block","unblock"],subject__isnull=False,reason="security"),
                name="support_reason_required"),
            models.CheckConstraint(condition=~Q(actor=models.F("subject")),name="support_no_self"),
        ]


class SocialFlow(models.Model):
    """Short-lived server intent. State and browser binding are stored as digests."""
    state_digest = models.CharField(max_length=64, primary_key=True)
    browser_digest = models.CharField(max_length=64)
    provider = models.CharField(max_length=12, choices=SocialIdentity.Provider.choices)
    action = models.CharField(max_length=10)
    account = models.ForeignKey(Account, null=True, on_delete=models.CASCADE)
    auth_version = models.PositiveBigIntegerField(null=True)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(provider__in=["yandex","vk"]), name="social_flow_provider"),
            models.CheckConstraint(condition=(
                Q(action="login", account=None, auth_version=None) |
                Q(action__in=["link","unlink","delete"], account__isnull=False, auth_version__isnull=False)
            ), name="social_flow_owner"),
        ]
