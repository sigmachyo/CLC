from apps.content.services import active_announcements
from .calendar import calendar_context, calendar_return
from .chronicle import REPORTS
from .resolver import resolve, upcoming_virtual, order
from django.http import Http404
from django.db.models import Q
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_safe
from .models import Event
from .services import public_occurrences
@require_safe
def event_list(request):
    context = calendar_context(request.GET)
    context["reports"] = REPORTS
    if not request.GET:
        context["posters"] = list(active_announcements().filter(
            Q(kind="information") | Q(kind="event", event__show_in_calendar=True)
        )[:6])
    return render(request, "events.html", context, status=400 if context["form"].errors else 200)


@require_safe
def event_detail(request,slug):
    event = get_object_or_404(Event.objects.select_related("cover"),status=Event.Status.PUBLISHED,slug=slug)
    rows = public_occurrences().filter(event=event)
    occurrence_id = request.GET.get("occurrence")
    if occurrence_id:
        import uuid
        try: parsed = uuid.UUID(occurrence_id)
        except ValueError: raise Http404
        occurrence = get_object_or_404(rows,public_id=parsed)
    elif "slot" in request.GET or "day" in request.GET:
        occurrence = resolve(event, request.GET.get("slot"), request.GET.get("day"))
        if not occurrence:
            raise Http404
    else:
        occurrence = rows.filter(effective_end_at__gt=timezone.now(), schedule_state="scheduled").order_by("effective_start_at", "pk").first()
        if event.kind == "recurring":
            candidates = upcoming_virtual(event_id=event.pk)
            occurrence = min(([occurrence] if occurrence else []) + candidates, key=order, default=None)
        if not occurrence:
            occurrence = rows.order_by("-effective_start_at","-pk").first()
    ended = bool(occurrence and occurrence.effective_end_at and occurrence.effective_end_at <= timezone.now())
    from django.conf import settings
    from apps.registration.services import registration_status
    status = "unavailable"
    paid = event.registration_mode == "paid"
    if (settings.ENABLE_REGISTRATION_SANDBOX and request.is_secure() and (not paid or settings.ENABLE_FINANCE_SANDBOX)
            and event.registration_mode in ("free", "paid") and occurrence and occurrence.pk and hasattr(occurrence, "admission")):
        status = registration_status(occurrence.admission, paid=paid)
    signup = not paid and status == "open"
    rates=[]
    if paid and status == "open":
        from apps.billing.checkout_views import offers
        rates=offers(occurrence.admission)
    return render(request, "event_detail.html", {"calendar_return": calendar_return(request.GET), "rates":rates,"event": event, "occurrence": occurrence, "ended": ended,
                                                  "signup":signup, "registration_status": status})
