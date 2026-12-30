"""Transactional local jobs. External provider calls are NOT supported here."""
from dataclasses import dataclass
from django.conf import settings
from datetime import timedelta, timezone as utc_timezone
from django.db import connection, transaction
from django.db.models import Case, IntegerField, Q, F, Value, When
from django.utils import timezone
from apps.accounts.maintenance import cleanup_sessions
from apps.accounts.verification import cleanup_expired_proofs
from .models import Job

@dataclass(frozen=True)
class Claim:
    job_id: int
    generation: int

def require_worker_database():
    if not connection.features.has_select_for_update_skip_locked:
        raise RuntimeError("Durable concurrent workers require row locks with SKIP LOCKED.")

def schedule_auth_cleanup(now=None):
    """Deterministic hourly job; caller may include operation in a transaction."""
    now = now or timezone.now()
    hour=now.astimezone(utc_timezone.utc).replace(minute=0,second=0,microsecond=0)
    return Job.objects.get_or_create(idempotency_key="auth.cleanup:"+hour.isoformat(),
        defaults={"kind":Job.Kind.AUTH_CLEANUP,"available_at":hour,
                  "expires_at":hour+timedelta(days=1),"priority":3})[0]

@transaction.atomic
def mark_unclaimable(now=None,limit=100):
    require_worker_database()
    if not 1<=limit<=500: raise ValueError("Invalid batch")
    now=now or timezone.now()
    # Do not terminate an in-flight job that still has a valid lease.
    candidates=Job.objects.filter(Q(state="queued")|Q(state="running",lease_until__lte=now)).filter(
        Q(expires_at__lte=now)|Q(attempts__gte=F("max_attempts")))
    rows=list(candidates.select_for_update(skip_locked=True).order_by("expires_at","pk")[:limit])
    for job in rows:
        job.state=Job.State.EXPIRED if job.expires_at<=now else Job.State.FAILED
        job.failure_code="deadline" if job.state==Job.State.EXPIRED else "attempts_exhausted"
        job.lease_until=None
        job.completed_at=now
        job.encrypted_code=None
        job.save(update_fields=["state","failure_code","lease_until","completed_at","encrypted_code"])
    return len(rows)

@transaction.atomic
def claim_job(now=None):
    require_worker_database()
    now=now or timezone.now()
    eligible=Job.objects.filter(Q(state="queued")|Q(state="running",lease_until__lte=now),
                                 available_at__lte=now,expires_at__gt=now,attempts__lt=F("max_attempts"))
    if not settings.ENABLE_FINANCE_SANDBOX:
        eligible=eligible.exclude(kind__in=[Job.Kind.PAYMENT_CHECK,Job.Kind.BILLING_NOTICE,Job.Kind.PAYMENT_SIGNAL])
    if not settings.ENABLE_LOCAL_AUTH_SANDBOX:
        eligible=eligible.exclude(kind=Job.Kind.OTP)
    # Old maintenance receives a turn after 30min. Actual per-kind quotas follow D13.2.
    eligible=eligible.annotate(effective_priority=Case(
        When(available_at__lte=now-timedelta(minutes=30),then=Value(0)),
        default=F("priority"),output_field=IntegerField()))
    job=eligible.select_for_update(skip_locked=True).order_by("effective_priority","available_at","pk").first()
    return _claim(job, now)


@transaction.atomic
def claim_specific(pk):
    now = timezone.now()
    job = Job.objects.select_for_update(skip_locked=True).filter(
        pk=pk, kind=Job.Kind.OTP, state=Job.State.QUEUED, available_at__lte=now,
        expires_at__gt=now, attempts__lt=F("max_attempts")).first()
    return _claim(job, now)


def _claim(job, now):
    if job is None: return None
    if job.kind == Job.Kind.OTP and job.failure_code == "dispatching":
        job.state = Job.State.FAILED
        job.failure_code = "uncertain"
        job.encrypted_code = None
        job.completed_at = now
        job.lease_until = None
        job.save()
        return None
    job.state=Job.State.RUNNING
    job.lease_generation+=1
    job.attempts+=1
    job.lease_until=min(job.expires_at,now+timedelta(seconds=30))
    job.save(update_fields=["state","lease_generation","attempts","lease_until"])
    return Claim(job.pk,job.lease_generation)

def _owned(job,claim,now):
    return job.state==Job.State.RUNNING and job.lease_generation==claim.generation and job.lease_until>now and job.expires_at>now

def execute_claim(claim, now=None):
    require_worker_database()
    if Job.objects.filter(pk=claim.job_id, kind=Job.Kind.OTP).exists():
        from .otp import deliver
        return deliver(claim)
    return _execute_local(claim, now)


@transaction.atomic
def _execute_local(claim,now=None):
    """Hold only a local DB transaction: side effects and completion commit together."""
    require_worker_database()
    now=now or timezone.now()
    job=Job.objects.select_for_update().get(pk=claim.job_id)
    if not _owned(job,claim,now): return False
    if job.kind == Job.Kind.PAYMENT_SIGNAL:
        from apps.billing.inbox import process
        process(job,now)
    elif job.kind == Job.Kind.BILLING_NOTICE:
        from apps.billing.notifications import simulate
        simulate(job,now)
    elif job.kind == Job.Kind.PAYMENT_CHECK:
        from apps.billing.polling import poll
        if not poll(job,now):
            return True
    elif job.kind == Job.Kind.SECURITY_NOTICE:
        from .notices import simulate
        simulate(job, now)
    elif job.kind == Job.Kind.AUTH_CLEANUP:
        cleanup_expired_proofs(now=now, limit=200)
        stale = list(Job.objects.filter(kind=Job.Kind.OTP, expires_at__lte=now,
            state__in=[Job.State.DONE, Job.State.EXPIRED, Job.State.FAILED]
        ).order_by("expires_at", "pk").values_list("pk", flat=True)[:200])
        Job.objects.filter(pk__in=stale).delete()
        cleanup_sessions(now)
        if settings.ENABLE_REGISTRATION_SANDBOX:
            from apps.registration.maintenance import cleanup
            cleanup(now)
    else:
        raise ValueError("Unsupported job kind")
    job.state=Job.State.DONE
    job.lease_until=None
    job.failure_code=""
    job.completed_at=timezone.now()
    job.save(update_fields=["state","lease_until","failure_code","completed_at"])
    return True

@transaction.atomic
def fail_claim(claim,now=None):
    """Only for this internal DB job after full rollback, never external unknown outcomes."""
    require_worker_database()
    now=now or timezone.now()
    job=Job.objects.select_for_update().get(pk=claim.job_id)
    if not _owned(job,claim,now): return False
    if job.kind == Job.Kind.OTP:
        # A DB error may follow mailbox acceptance. Preserve the dispatch fence.
        return False
    due=now+timedelta(seconds=min(120,30*job.attempts))
    retry=job.attempts<job.max_attempts and due<job.expires_at
    job.state=Job.State.QUEUED if retry else Job.State.FAILED
    if retry: job.available_at=due
    job.completed_at=None if retry else now
    job.lease_until=None
    job.failure_code="local_db_error"
    job.save(update_fields=["state","available_at","lease_until","failure_code","completed_at"])
    return True
