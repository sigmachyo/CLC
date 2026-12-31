from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from apps.events.services import next_service
from django.utils import timezone
from . import live
from .models import BroadcastSource
from .services import link,visible


@require_GET
def watch(request):
    return render(request,"live.html",dict(live=live.snapshot(),schedule=live.scheduled(),
        service=next_service(),regular_service_start=live.weekly_service_start(),
        recording=visible().filter(kind="service").first()))


@protected
@require_http_methods(["GET","POST"])
def dashboard(request):
    key = session_id(request)
    _,grants = editor(key,live.CAPS)
    post = request.POST if request.method=="POST" else None
    action = post.get("action") if post is not None else None
    form = live.Binding(post if action=="bind" else None)
    errors = []
    try:
        if post is not None:
            if action=="confirm":
                live.confirm(key,post.get("token",""),post.get("credential",""))
                return redirect("cms_live")
            if action=="bind" and form.is_valid():
                data = form.cleaned_data
                review = live.review(key,action,data["occurrence"],binding=[*data["url"],data["priority"]])
                return render(request,"cms/live_check.html",review)
            if action!="bind":
                raw = post.get("source","")
                if not raw.isascii() or not raw.isdigit() or len(raw)>18:
                    raise ValidationError("Проверьте источник.")
                source = get_object_or_404(BroadcastSource,pk=int(raw))
                review = live.review(key,action,source.broadcast.occurrence,source.pk)
                return render(request,"cms/live_check.html",review)
    except ValidationError as error:
        errors = error.messages
    rows = BroadcastSource.objects.select_related("broadcast__occurrence__event").order_by("-pk")
    page = Paginator(rows,20).get_page(request.GET.get("page"))
    now = timezone.now()
    for source in page:
        source.can_extend = (source.state == "live" and not source.extended
            and source.observed_at <= now < source.expires_at
            and source.meeting_revision == source.broadcast.occurrence.revision)
        source.url = link(source)
    return render(request,"cms/live.html",dict(page=page,form=form,errors=errors,
        configure="live.configure" in grants,override="live.override" in grants,
        verified=live.snapshot()),status=400 if post is not None else 200)
