"""Transactional security notice simulation. No transport or external effects."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.accounts.verification import _digest, _require_sandbox
from .models import Job, SecurityNotice


def binding(contact):
    return _digest("security-contact", contact.pk, contact.account_id, contact.email, contact.verified_at)


@transaction.atomic
def enqueue(event, contact):
    _require_sandbox()
    now = timezone.now()
    job, created = Job.objects.get_or_create(
        idempotency_key=f"security.notice:{event.pk}",
        defaults={"kind": Job.Kind.SECURITY_NOTICE, "priority": 0, "available_at": now,
                  "expires_at": now + timedelta(hours=24)})
    if created:
        SecurityNotice.objects.create(job=job, identity=contact, contact_binding=binding(contact))
    return job


def simulate(job, now):
    from django.conf import settings
    notice = SecurityNotice.objects.select_for_update().get(job=job)
    if notice.simulated_at or notice.suppressed_at:
        return
    contact = notice.identity
    if (settings.ENABLE_LOCAL_AUTH_SANDBOX and contact and contact.verified_at
            and contact.account.is_active and binding(contact) == notice.contact_binding):
        notice.simulated_at = now
    else:
        notice.suppressed_at = now
    notice.save(update_fields=["simulated_at", "suppressed_at"])
