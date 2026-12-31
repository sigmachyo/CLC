"""Read-only shortcuts. Destination services recheck authorization."""
from uuid import uuid4

from django.conf import settings
from django.db.models import Q

from apps.core.models import Job
from apps.events.models import EventOccurrence
from apps.events.editorial import CAPS as EVENT_CAPS
from .models import DESK_CAPABILITIES


def workspace(session,active,grants,now):
    if len(grants)>100:
        pairs=set(active.values_list("capability","scope_type").distinct())
    else:
        pairs={(g.capability,g.scope_type) for g in grants}
    global_caps={cap for cap,scope in pairs if scope=="global"}
    event_caps={cap for cap,scope in pairs if scope in ("global","event")}
    caps={cap for cap,scope in pairs}
    data={
        "modules":{cap.split(".")[0] for cap in global_caps},
        "pages":any(cap.startswith("content.") for cap in global_caps),
        "create_notice":"content.edit" in global_caps,
        "create_event":"event.manage" in global_caps,
        "create_material":uuid4() if "media.manage" in global_caps else None,
        "events":bool(event_caps.intersection(EVENT_CAPS)),
        "desk":settings.ENABLE_REGISTRATION_SANDBOX and bool(caps.intersection(DESK_CAPABILITIES)),
        "library":any(cap.startswith("media.") for cap in global_caps),
        "live":any(cap.startswith("live.") for cap in global_caps),
        "payments":settings.ENABLE_FINANCE_SANDBOX and (bool(event_caps.intersection({"finance.view","finance.reconcile"}))
            or ("finance.export" in event_caps and session.method=="webauthn")),
    }
    if data["events"]:
        allowed=active.filter(capability__in=EVENT_CAPS,scope_type="event")
        rows=EventOccurrence.objects.filter(event__status="published",schedule_state="scheduled",
            effective_end_at__gt=now).select_related("event")
        if not global_caps.intersection(EVENT_CAPS):
            rows=rows.filter(event_id__in=allowed.values("event_id"))
        data["upcoming"]=list(rows.order_by("effective_start_at","pk")[:4])
    if settings.ENABLE_REGISTRATION_SANDBOX and event_caps.intersection({"registration.view","registration.manage","pricing.manage"}):
        allowed=active.filter(capability__in=["registration.view","registration.manage","pricing.manage"])
        admissions=EventOccurrence.objects.filter(event__status="published",schedule_state="scheduled",
            event__registration_mode__in=["free","paid"] if settings.ENABLE_FINANCE_SANDBOX else ["free"],
            effective_end_at__gt=now).select_related("event")
        if not global_caps.intersection({"registration.view","registration.manage","pricing.manage"}):
            admissions=admissions.filter(event_id__in=allowed.filter(scope_type="event").values("event_id"))
        data["admissions"]=list(admissions.order_by("effective_start_at","pk")[:5])
    if data["payments"] and "finance.view" in event_caps:
        from apps.billing.models import Order
        from apps.billing.report import flagged_rows, attention
        orders=flagged_rows(Order.objects.filter(amount__gt=0)).filter(attention(now))
        if "finance.view" not in global_caps:
            scoped=active.filter(capability="finance.view",scope_type="event")
            orders=orders.filter(admission__occurrence__event_id__in=scoped.values("event_id"))
        data["reviews"]=list(orders.order_by("admission__occurrence__event__title","admission__occurrence__public_id")
            .values("admission__occurrence__event__title","admission__occurrence__public_id").distinct()[:5])
    if settings.ENABLE_FINANCE_SANDBOX and "finance.reconcile" in global_caps:
        from apps.billing.models import PaymentSignal
        data["unmatched"]=PaymentSignal.objects.filter(unmatched=True).exists()
    if "system.status" in global_caps:
        data["system_status"]=True
        data["job_problems"]=Job.objects.filter(Q(state="failed")|Q(state="expired")|
            Q(state="running",lease_until__lte=now)).order_by("-created_at").values("kind","state","created_at")[:5]
    data["site_section"] = bool(data["modules"].intersection(
        {"content", "media", "live", "verse", "places", "contact", "groups", "ministry", "prayer"}))
    data["events_section"] = bool(data["events"] or data["payments"] or data.get("admissions") or data["desk"])
    return data
