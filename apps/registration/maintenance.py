"""Retire transient guest credentials without touching bookings or order history."""
from django.db import transaction
from django.utils import timezone

from .models import GuestProof,Recovery
from .services import guard


@transaction.atomic
def cleanup(now=None,limit=200):
    guard()
    if not 1<=limit<=500:
        raise ValueError("Invalid cleanup batch")
    now=now or timezone.now()
    removed=0
    for model in (GuestProof,Recovery):
        expired=model.objects.filter(expires_at__lte=now)
        keys=list(expired.select_for_update(skip_locked=True).order_by("expires_at","pk")
                  .values_list("pk",flat=True)[:limit])
        if keys:
            removed+=expired.filter(pk__in=keys).delete()[0]
    return removed
