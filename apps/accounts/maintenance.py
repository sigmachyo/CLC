"""Bound each table independently. Session expiry does not remove audit evidence."""
from django.contrib.sessions.models import Session
from django.db import transaction

from .models import PasskeyIntent, FactorReplacement, StaffRecoveryCode, StaffChallenge, StaffSession, GrantIntent, SessionIntent


@transaction.atomic
def cleanup_sessions(now, limit=200):
    if not 1 <= limit <= 500:
        raise ValueError("Invalid batch size")
    removed = 0
    for model in (StaffSession, PasskeyIntent, SessionIntent, GrantIntent, StaffChallenge, FactorReplacement, StaffRecoveryCode, Session):
        deadline = "expire_date" if model is Session else "expires_at"
        expired = model.objects.filter(**{deadline + "__lte": now})
        keys = list(expired.select_for_update(skip_locked=True).order_by(
            deadline, "pk").values_list("pk", flat=True)[:limit])
        if keys:
            removed += expired.filter(pk__in=keys).delete()[0]
    return removed
