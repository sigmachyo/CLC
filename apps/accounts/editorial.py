"""Global editorial grants only. Writers acquire locks before checking grants."""
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from .mfa import current_grants
from .models import Account, StaffAccess, StaffSession
from .policy import valid_session
from .verification import _require_sandbox


def editor(key, capabilities, *, write=False):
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
    rows = current_grants(session.staff, now).filter(scope_type="global", capability__in=capabilities)
    if write:
        rows = rows.select_for_update()
    grants = {row.capability: row for row in rows}
    if not grants:
        raise PermissionDenied
    if write:
        session.last_activity_at = now
        session.save(update_fields=["last_activity_at"])
    return session, grants
