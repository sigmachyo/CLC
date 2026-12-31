from django.shortcuts import render, get_object_or_404, redirect
from django.views.decorators.http import require_safe
from apps.events.services import next_service
from .models import Page
from .services import homepage_data, active_announcements
@require_safe
def home(request):
    raw = request.GET.get("notices", "0")
    offset = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 5 else 0
    from django.db.models import F
    from .models import PageBlock
    from .editorial import FIELDS
    rows=list(PageBlock.objects.filter(revision__page__code="home",
        revision__page__published_revision_id=F("revision_id"),revision__published_at__isnull=False)
        .values(*FIELDS,"revision__title","revision__body"))
    layout=None
    if rows:
        layout=dict(title=rows[0]["revision__title"],body=rows[0]["revision__body"],blocks=rows)
    return render(request,"home.html",home_context(offset=offset,layout=layout))


def home_context(revision=None,offset=0,layout=None):
    from .editorial import home_defaults,snapshot
    landing = layout is None and revision is None
    layout=layout or (snapshot(revision) if revision else home_defaults())
    from apps.library.services import visible
    from apps.library.live import scheduled, weekly_service_start
    from .verses import published
    from django.utils import timezone
    upcoming_broadcast = next(iter(scheduled()), None) if landing else None
    return dict(homepage_data(offset=offset),intro=layout, landing=landing,
        upcoming_broadcast=upcoming_broadcast, daily_verse=published(timezone.localdate()) if landing else None,
        regular_service_start=weekly_service_start() if landing else None,
        featured_podcast=visible().filter(kind="podcast").first() if landing else None,
        recent_materials=visible().select_related("catalog")[:3] if landing else (),
        sections=[block for block in layout["blocks"] if not block["hidden"]])

@require_safe
def simple_page(request,code):
    item = Page.objects.filter(code=code,published_revision__page__code=code,
        published_revision__published_at__isnull=False).select_related("published_revision").first()
    return render(request, "info.html", info_context(code, item.published_revision if item else None))


def next_intake(event_id):
    from django.utils import timezone
    from apps.events.services import upcoming
    from apps.events.resolver import upcoming_virtual,order
    from apps.events.models import Event
    now=timezone.now()
    event=Event.objects.filter(pk=event_id,status="published").first()
    if not event:
        return None
    row=upcoming(now).filter(event_id=event_id,effective_start_at__gt=now).first()
    if event.kind=="recurring":
        computed=upcoming_virtual(now,include_running=False,event_id=event_id)
        return min(([row] if row else [])+computed,key=order,default=None)
    return row


def info_context(code, revision):
    return {"code": code, "title": revision.title if revision else Page.Code(code).label, "revision": revision,
        "blocks": revision.blocks.filter(hidden=False) if revision else [],
        "intake":next_intake(revision.alpha_event_id) if code=="alpha" and revision and revision.alpha_event_id else None,
        "service":next_service() if code in ["about","visit"] else None}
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


@require_safe
def legacy_public(request, target):
    from django.urls import reverse
    if target == "cities":
        return redirect(reverse("places") + "#cities")
    return redirect(target)
