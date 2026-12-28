from django.shortcuts import render, get_object_or_404, redirect
from django.views.decorators.http import require_safe
from apps.events.services import next_service
from apps.church.models import ContactPoint
from .models import Page
from .services import homepage_data, active_announcements
@require_safe
def home(request):
    raw = request.GET.get("notices", "0")
    offset = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 5 else 0
    return render(request, "home.html", homepage_data(offset=offset))
@require_safe
def simple_page(request,code):
    item = Page.objects.filter(code=code,published_revision__page__code=code,
        published_revision__published_at__isnull=False).select_related("published_revision").first()
    return render(request, "info.html", info_context(code, item.published_revision if item else None))


def info_context(code, revision):
    contacts = ContactPoint.objects.filter(approved=True,withdrawn_at__isnull=True,
        verified_at__isnull=False).order_by("position","pk")[:12] if code=="visit" else []
    return {"code": code, "title": revision.title if revision else Page.Code(code).label, "revision": revision,
        "blocks": revision.blocks.filter(hidden=False) if revision else [],
        "service":next_service() if code in ["about","visit"] else None,"contacts":contacts}
@require_safe
def announcement_detail(request,slug):
    item = get_object_or_404(active_announcements(),slug=slug)
    if item.occurrence_id:
        from django.urls import reverse
        return redirect(reverse("event_detail", args=[item.event.slug]) + "?occurrence=" + str(item.occurrence.public_id))
    if item.event_id:
        return redirect("event_detail",slug=item.event.slug)
    return render(request,"announcement.html",{"item":item})
@require_safe
def legacy_events(request):
    return redirect("events")
