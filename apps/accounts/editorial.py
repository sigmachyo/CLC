"""Editorial permissions with explicit scope. Writers acquire locks before checking grants."""
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from django.db.models import Q
from .mfa import current_grants
from .models import Account, StaffAccess, StaffSession
from .policy import valid_session
from .verification import _require_sandbox


def editor(key, capabilities, *, write=False, event_id=None, occurrence_id=None):
    _require_sandbox()
    if write:
        owner = StaffSession.objects.filter(pk=key).values_list("staff__account_id", flat=True).first()
        if not owner:
            raise PermissionDenied
        Account.objects.select_for_update().get(pk=owner)
        StaffAccess.objects.select_for_update().get(account_id=owner)
        if not StaffSession.objects.select_for_update().filter(pk=key).first():
            raise PermissionDenied
    now = timezone.now()
    session = valid_session(key, now)
    if not session:
        raise PermissionDenied
    scope = Q(scope_type="global")
    if event_id is not None:
        scope |= Q(scope_type="event", event_id=event_id)
        if occurrence_id is not None:
            scope |= Q(scope_type="occurrence", occurrence_id=occurrence_id, occurrence__event_id=event_id)
    rows = current_grants(session.staff, now).filter(scope, capability__in=capabilities).order_by("scope_type", "pk")
    if write:
        rows = rows.select_for_update(of=("self",))
    grants = {row.capability: row for row in rows}
    if not grants:
        raise PermissionDenied
    if write:
        session.last_activity_at = now
        session.save(update_fields=["last_activity_at"])
    return session, grants
