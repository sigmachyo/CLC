from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.staff import protected, session_id
from apps.accounts.editorial import editor
from apps.events.models import Event, EventOccurrence
from .directory import FORMS, CAPS, change, projection
from .models import DirectoryEntry, Location


@require_GET
def places(request):
    locations = Location.objects.filter(approved=True, withdrawn_at=None, verified_at__isnull=False,
                                        catalog_visible=True).order_by("name", "pk")
    return render(request, "places.html", {"page": Paginator(locations, 20).get_page(request.GET.get("page"))})


@protected
@require_GET
def directory(request):
    _, grants = editor(session_id(request), CAPS)
    rows = DirectoryEntry.objects.select_related("contact", "location").order_by("pk")
    return render(request, "cms/directory.html", {"page": Paginator(rows, 20).get_page(request.GET.get("page")),
        "edit": "content.edit" in grants, "contact_id": uuid4(), "location_id": uuid4()})


@protected
@require_http_methods(["GET", "POST"])
def edit(request, kind, pk):
    if kind not in FORMS:
        raise Http404
    key = session_id(request)
    _, grants = editor(key, CAPS)
    entry = DirectoryEntry.objects.select_related("contact", "location").filter(pk=pk).first()
    if (entry and not getattr(entry, kind+"_id")) or (not entry and "content.edit" not in grants):
        raise Http404
    item = projection(entry) if entry else None
    post = request.POST if request.method == "POST" else None
    action = post.get("action") if post is not None else None
    form = FORMS[kind](post if action == "save" else None, initial=entry.draft if entry else {},
                       instance=item if action != "save" else None)
    context = dict(entry=entry, item=item, form=form, kind=kind, edit="content.edit" in grants,
                   publish="content.publish" in grants)
    if entry and entry.location_id:
        context.update(events=Event.objects.filter(default_location=item).count(),
                       overrides=EventOccurrence.objects.filter(location_override=item).count())
    if post is not None:
        try:
            if action != "save" or form.is_valid():
                raw = post.get("generation", "")
                if not raw.isascii() or not raw.isdigit() or len(raw)>10:
                    raise ValidationError("Проверьте версию записи.")
                change(key, pk, kind, int(raw), action, post, confirmed=post.get("confirm")=="on")
                return redirect("cms_directory_item", kind=kind, pk=pk)
        except ValidationError as error:
            context["errors"] = error.messages
    return render(request, "cms/directory_item.html", context, status=400 if post is not None else 200)
