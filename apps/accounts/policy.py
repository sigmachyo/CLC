"""Staff preauthorization for authenticated sessions.
session_id must be looked up from a protected server-side session, not a request argument.
This is not final authorization for a mutation: sensitive operations must also
require action-bound step-up and recheck in their domain transaction.
"""
from datetime import timedelta
from django.utils import timezone
from django.db.models import F, Q
from .models import CAPABILITIES, DESK_CAPABILITIES, EmailIdentity, PermissionGrant, StaffSession
from apps.events.models import EventOccurrence

HIGH_RISK = {"account.support","live.configure","live.override","access.manage","system.configure","audit.view","finance.export","registration.export"}

def allows(*, user_id, session_id, capability, event_id=None, occurrence_id=None, now=None):
    if capability not in CAPABILITIES:
        return False
    now = now or timezone.now()
    if occurrence_id is not None:
        actual_event = EventOccurrence.objects.filter(pk=occurrence_id).values_list("event_id",flat=True).first()
        if actual_event is None or (event_id is not None and actual_event != event_id):
            return False
        event_id = actual_event
    session = valid_session(session_id, now, high_risk=capability in HIGH_RISK)
    if not session or session.staff.account_id != user_id:
        return False
    grants=PermissionGrant.objects.filter(staff=session.staff,capability=capability,
        revoked_at__isnull=True,valid_from__lte=now).filter(Q(valid_until__isnull=True)|Q(valid_until__gt=now))
    if capability in DESK_CAPABILITIES:
        return occurrence_id is not None and grants.filter(scope_type="occurrence",occurrence_id=occurrence_id).exists()
    scope=Q(scope_type="global")
    if event_id is not None: scope |= Q(scope_type="event",event_id=event_id)
    if occurrence_id is not None: scope |= Q(scope_type="occurrence",occurrence_id=occurrence_id)
    return grants.filter(scope).exists()


def valid_session(session_id, now=None, *, high_risk=False):
    session = StaffSession.objects.select_related("staff__account").filter(
        id=session_id,method=F("staff__factor_type"),method__in=("totp", "webauthn"),staff__account__is_active=True,
        staff__status="active",revoked_at__isnull=True,
    ).first()
    if not session:
        return None
    now = now or timezone.now()
    if not session.issued_at <= now < session.expires_at or session.mfa_verified_at > now or session.last_activity_at > now:
        return None
    if session.auth_version != session.staff.account.auth_version or session.access_version != session.staff.access_version:
        return None
    if now-session.issued_at >= timedelta(hours=8) or now-session.last_activity_at >= timedelta(minutes=15 if high_risk else 30):
        return None
    # Current verified contact alone does not grant staff or permissions.
    if not EmailIdentity.objects.filter(account_id=session.staff.account_id,verified_at__isnull=False).exists():
        return None
    return session
