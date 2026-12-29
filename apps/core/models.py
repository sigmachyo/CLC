from django.db import models
from django.db.models import Q, F

class Job(models.Model):
    """Durable local queue foundation. No external I/O job types enabled."""
    class Kind(models.TextChoices):
        OTP = "auth.otp", "Код подтверждения"
        PAYMENT_SIGNAL = "payment.signal", "Сверка входящего сигнала"
        BILLING_NOTICE = "billing.notice", "Тестовое подтверждение заказа"
        PAYMENT_CHECK = "payment.check", "Проверка тестовой попытки"
        AUTH_CLEANUP = "auth.cleanup", "Очистка проверочных операций"
        SECURITY_NOTICE = "security.notice", "Событие безопасности"
    class State(models.TextChoices):
        QUEUED = "queued", "Ожидает"
        RUNNING = "running", "В работе"
        DONE = "done", "Завершено"
        FAILED = "failed", "Не выполнено"
        EXPIRED = "expired", "Просрочено"
    encrypted_code = models.BinaryField(null=True, editable=False)
    kind = models.CharField(max_length=32,choices=Kind.choices)
    idempotency_key = models.CharField(max_length=100,unique=True)
    state = models.CharField(max_length=12,choices=State.choices,default=State.QUEUED)
    priority = models.PositiveSmallIntegerField(default=3)
    available_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    lease_until = models.DateTimeField(null=True,blank=True)
    lease_generation = models.PositiveBigIntegerField(default=0)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=3)
    failure_code = models.CharField(max_length=32, blank=True)
    completed_at = models.DateTimeField(null=True,blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=["auth.otp", "auth.cleanup", "security.notice", "payment.check", "billing.notice", "payment.signal"]),name="core_job_kind_allowed"),
            models.CheckConstraint(condition=(
                Q(kind="auth.otp", state__in=["queued", "running"], encrypted_code__isnull=False)
                | (Q(encrypted_code=None) & ~(Q(kind="auth.otp") & Q(state__in=["queued", "running"])))
            ), name="core_otp_live_payload"),
            models.CheckConstraint(condition=Q(state__in=["queued","running","done","failed","expired"]),name="core_job_state_allowed"),
            models.CheckConstraint(condition=Q(priority__lte=3,max_attempts__gte=1,max_attempts__lte=10,attempts__lte=F("max_attempts")),name="core_job_attempt_bounds"),
            models.CheckConstraint(condition=Q(expires_at__gt=F("available_at")),name="core_job_deadline"),
            models.CheckConstraint(condition=Q(state="running",lease_until__isnull=False)|(~Q(state="running")&Q(lease_until__isnull=True)),name="core_job_lease_state"),
        ]
        indexes = [
            models.Index(fields=["priority","available_at","id"],condition=Q(state="queued"),name="core_job_due"),
            models.Index(fields=["lease_until"],condition=Q(state="running"),name="core_job_lease"),
            models.Index(fields=["expires_at"],name="core_job_expiry"),
        ]


class SecurityNotice(models.Model):
    """Restricted outbox. Only contact references, no message bodies or credentials."""
    job = models.OneToOneField(Job, on_delete=models.CASCADE)
    identity = models.ForeignKey("accounts.EmailIdentity", null=True, on_delete=models.SET_NULL)
    contact_binding = models.CharField(max_length=64)
    simulated_at = models.DateTimeField(null=True)
    suppressed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(simulated_at=None) | Q(suppressed_at=None),
                                   name="notice_single_outcome"),
        ]


class ServicePulse(models.Model):
    component = models.CharField(max_length=16,primary_key=True)
    observed_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(component__in=["worker","scheduler"]),
                                   name="known_service_pulse")
        ]
