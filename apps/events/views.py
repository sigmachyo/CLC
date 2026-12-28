from datetime import timedelta
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_safe
from .models import Event
from .services import public_occurrences
@require_safe
def event_list(request):
    now = timezone.now()
    rows = public_occurrences().filter(event__show_in_calendar=True,
        effective_end_at__gt=now,effective_start_at__lt=now+timedelta(days=30)).order_by("effective_start_at","pk")
    from django.core.paginator import Paginator
    page = Paginator(rows,20).get_page(request.GET.get("page"))
    return render(request,"events.html",{"page_obj":page})
@require_safe
def event_detail(request,slug):
    event = get_object_or_404(Event,status=Event.Status.PUBLISHED,slug=slug)
    rows = public_occurrences().filter(event=event)
    occurrence_id = request.GET.get("occurrence")
    if occurrence_id:
        import uuid
        from django.http import Http404
        try: parsed = uuid.UUID(occurrence_id)
        except ValueError: raise Http404
        occurrence = get_object_or_404(rows,public_id=parsed)
    else:
        occurrence = rows.filter(effective_end_at__gt=timezone.now()).order_by("effective_start_at").first()
        if not occurrence:
            occurrence = rows.order_by("-effective_start_at","-pk").first()
    return render(request,"event_detail.html",{"event": event,"occurrence":occurrence})
