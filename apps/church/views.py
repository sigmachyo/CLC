from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.db.models import Q
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.staff import protected, session_id
from apps.accounts.editorial import editor
from apps.events.models import Event, EventOccurrence
from .directory import FORMS, CAPS, CONTACT, PLACES, change, projection, sites, due
from .models import DirectoryEntry, Location, RegionalChurch


def selection(request, rows):
    raw = request.GET.get("item")
    if raw is None:
        return rows
    if not raw.isascii() or not raw.isdigit() or len(raw)>18:
        raise Http404
    return rows.filter(pk=int(raw))


@require_GET
def places(request):
    locations = Location.objects.filter(approved=True, withdrawn_at=None, verified_at__isnull=False,
                                        catalog_visible=True).order_by("name", "pk")
    allowed = sites()
    return render(request, "places.html", {
        "page": Paginator(selection(request, locations), 20).get_page(request.GET.get("page")),
        "cities": Paginator(region_rows(allowed), 20).get_page(request.GET.get("cities")),
        "sites": allowed,
    })


def region_rows(allowed):
    return RegionalChurch.objects.filter(approved=True, withdrawn_at=None, verified_at__gt=due("region", True)
        ).filter(~Q(email="") | Q(website__in=allowed)).order_by("city", "name", "pk")


@require_GET
def regions(request):
    allowed = sites()
    rows = region_rows(allowed)
    return render(request, "regions.html", {"sites": allowed,
        "page": Paginator(selection(request, rows), 20).get_page(request.GET.get("page"))})


@protected
@require_GET
def directory(request):
    _, grants = editor(session_id(request), CAPS)
    rows = DirectoryEntry.objects.select_related("contact", "location", "region").order_by("pk")
    if not grants.keys() & set(CONTACT):
        rows = rows.filter(contact=None)
    if not grants.keys() & set(PLACES):
        rows = rows.filter(contact__isnull=False)
    review = request.GET.get("review") == "1"
    if review:
        rows = rows.filter(Q(region__approved=True, region__verified_at__lte=due("region")) |
                           Q(location__approved=True, location__verified_at__lte=due("location")))
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    for entry in page:
        item = projection(entry)
        if item.approved and item.verified_at and not entry.contact_id:
            entry.overdue = item.verified_at <= due("region" if entry.region_id else "location")
            entry.expired = bool(entry.region_id and (item.verified_at <= due("region", True)
                or (not item.email and item.website not in sites())))
    return render(request, "cms/directory.html", {"page": page, "review": review, "region_id": uuid4(),
        "edit_contact": "contact.edit" in grants, "edit_places":"places.edit" in grants, "contact_id": uuid4(), "location_id": uuid4()})


@protected
@require_http_methods(["GET", "POST"])
def edit(request, kind, pk):
    if kind not in FORMS:
        raise Http404
    key = session_id(request)
    edit_cap, publish_cap = CONTACT if kind=="contact" else PLACES
    _, grants = editor(key, [edit_cap,publish_cap])
    entry = DirectoryEntry.objects.select_related("contact", "location", "region").filter(pk=pk).first()
    if (entry and not getattr(entry, kind+"_id")) or (not entry and edit_cap not in grants):
        raise Http404
    item = projection(entry) if entry else None
    post = request.POST if request.method == "POST" else None
    action = post.get("action") if post is not None else None
    form = FORMS[kind](post if action == "save" else None, initial=entry.draft if entry else {},
                       instance=item if action != "save" else None)
    context = dict(entry=entry, item=item, form=form, kind=kind, edit=edit_cap in grants,
                   publish=publish_cap in grants)
    if entry and entry.region_id and item.approved:
        context["expired"] = not item.verified_at or item.verified_at <= due("region", True) or (
            not item.email and item.website not in sites())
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
