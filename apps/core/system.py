"""Bounded local CMS diagnostics. Never call providers or expose job keys."""
from datetime import timedelta

from django.db import connection,transaction
from django.db.models import F,Q
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from apps.accounts.editorial import editor
from apps.accounts.staff import protected,session_id
from apps.content.models import VerseDay,PageSchedule,AnnouncementRevision
from apps.events.models import EventRevision
from .models import Job,ServicePulse

PULSES={"worker":("Обработчик задач",timedelta(seconds=90)),
        "scheduler":("Планировщик",timedelta(minutes=90))}


@transaction.atomic
def heartbeat(component,now=None):
    if component not in PULSES:
        raise ValueError("Unknown component")
    now=now or timezone.now()
    row,created=ServicePulse.objects.select_for_update().get_or_create(
        component=component,defaults={"observed_at":now})
    if not created and row.observed_at<now:
        row.observed_at=now
        row.save(update_fields=["observed_at"])


def snapshot(now):
    pulses=dict(ServicePulse.objects.values_list("component","observed_at"))
    results=[]
    for key,(title,ttl) in PULSES.items():
        seen=pulses.get(key)
        if not seen or seen>now:
            status="Нет достоверных данных"
        elif now-seen>ttl:
            status="Сведения устарели"
        else:
            status="Недавно работал"
        results.append((title,status,seen))
    today=timezone.localdate(now)
    planned=VerseDay.objects.filter(day__range=(today,today+timedelta(days=6)),
        verse__state="approved",verse__valid_from__lte=F("day")).filter(
            Q(verse__valid_until=None)|Q(verse__valid_until__gte=F("day"))).count()
    cutoff=now-timedelta(minutes=5)
    delayed=(PageSchedule.objects.filter(due__lte=cutoff).exists() or
        AnnouncementRevision.objects.filter(phase="scheduled",show_from__lte=cutoff).exists() or
        EventRevision.objects.filter(phase="scheduled",due__lte=cutoff).exists())
    oldest=Job.objects.filter(state="queued",available_at__lte=now).order_by("available_at").values_list(
        "available_at",flat=True).first()
    return dict(observed=now,pulses=results,planned=planned,delayed=delayed,oldest=oldest,
                postgres=connection.vendor=="postgresql")


@protected
@require_GET
def status(request):
    from django.core.paginator import Paginator
    from django.http import Http404
    editor(session_id(request),["system.status"])
    now=timezone.now()
    selected=request.GET.get("kind","")
    if selected and selected not in Job.Kind.values:
        raise Http404
    issues=Job.objects.filter(Q(state__in=["expired","failed"],completed_at__gte=now-timedelta(days=7))|
        Q(state="running",lease_until__lte=now)|Q(state="queued",expires_at__lte=now))
    if selected:
        issues=issues.filter(kind=selected)
    page=Paginator(issues.only("kind","created_at","state","attempts").order_by("-created_at","-pk"),25
                   ).get_page(request.GET.get("page"))
    return render(request,"accounts/system.html",dict(snapshot(now),page=page,selected=selected,kinds=Job.Kind.choices))
