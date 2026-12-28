"""Bounded local retries. Never release a reservation on timeout."""
from datetime import timedelta
from secrets import randbelow
from uuid import UUID

from django.utils import timezone

from apps.core.models import Job
from .models import Attempt
from .settlement import check


def enqueue(attempt):
    now=timezone.now()
    return Job.objects.get_or_create(idempotency_key=f"payment.check:{attempt.pk}",defaults={
        "kind":Job.Kind.PAYMENT_CHECK,"priority":0,"max_attempts":10,
        "available_at":now+timedelta(seconds=30),"expires_at":now+timedelta(hours=2)})[0]


def poll(job,now):
    pk=UUID(job.idempotency_key.split(":")[1])
    if not Attempt.objects.filter(pk=pk,state__in=["pending","unknown"]).exists():
        return True
    result=check(pk)
    if result in ("success","failed","review","conflict"):
        return True
    delay=min(600,30*2**(job.attempts-1))
    due=now+timedelta(seconds=delay+randbelow(delay//4+1))
    job.lease_until=None
    if job.attempts<job.max_attempts and due<job.expires_at:
        job.available_at=due
        job.state=Job.State.QUEUED
        job.failure_code=""
    else:
        job.state=Job.State.FAILED
        job.failure_code="payment_review"
        job.completed_at=now
    job.save()
    return False
