from uuid import uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.db.models import F, Q, Window
from django.db.models.functions import RowNumber
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from .models import Material
from .previews import cover_path, sources_with_previews
from .services import visible, current, link, embed, playback, Metadata, Attachment, CAPS, change


@require_GET
def listing(request,kind=""):
    kind = kind or request.GET.get("kind","")
    if kind and kind not in Material.Kind.values:
        raise Http404
    rows = visible().select_related("catalog").order_by("-published_at", "title", "pk")
    query = request.GET.get("q", "").strip()[:120]
    for word in query.split()[:10]:
        rows = rows.filter(Q(title__icontains=word) | Q(speaker__icontains=word))
    oldest = request.GET.get("sort") == "oldest"
    if oldest:
        rows = rows.order_by("published_at", "title", "pk")
    if kind:
        rows = rows.filter(kind=kind)
    elif not query and not oldest:
        rows = rows.annotate(shelf_index=Window(
            expression=RowNumber(), partition_by=[F("kind")],
            order_by=[F("published_at").desc(), F("title"), F("pk")],
        )).order_by("shelf_index", "-published_at", "pk")
    page = Paginator(rows.prefetch_related(sources_with_previews()), 12).get_page(request.GET.get("page"))
    for item in page:
        item.preview_image = cover_path(item.preview_sources)
        item.quick_embed = next(filter(None, map(embed, item.preview_sources)), "")
        item.platform_link = bool(item.preview_sources) and not item.quick_embed
    shelves = []
    for code, label in Material.Kind.choices:
        items = [item for item in page if item.kind == code]
        if items:
            shelves.append((code, label, items))
    featured = None
    sources = []
    if kind == "podcast" and not (query or oldest) and page.number == 1 and page.object_list:
        featured = page.object_list[0]
        sources = [playback(source) for source in featured.preview_sources if link(source)]
    return render(request, "library.html", dict(page=page, shelves=shelves, kind=kind,
        kinds=Material.Kind.choices, q=query, oldest=oldest, featured=featured, featured_sources=sources))


@require_GET
def detail(request,pk):
    item = get_object_or_404(visible().select_related("catalog"),pk=pk)
    approved_sources = list(current().filter(material=item))
    sources = [playback(s) for s in approved_sources if link(s)]
    if not sources:
        raise Http404
    return render(request,"material.html",dict(item=item,sources=sources,
        external_player_only=not any(source["embed"] for source in sources),
        preview_image=cover_path(approved_sources)))


@protected
@require_GET
def dashboard(request):
    _,grants = editor(session_id(request),CAPS)
    rows = Material.objects.exclude(status="revoked").order_by("title","pk")
    if request.GET.get("review")=="1":
        rows = rows.exclude(pk__in=visible().values("pk"))
    return render(request,"cms/library.html",dict(page=Paginator(rows,20).get_page(request.GET.get("page")),
        publish="media.publish" in grants, edit="media.manage" in grants,new=uuid4(),review=request.GET.get("review")=="1"))


class Decision(forms.Form):
    generation = forms.IntegerField(min_value=0,max_value=2**31-1)
    source = forms.IntegerField(required=False,min_value=1,max_value=2**63-1)
    confirm = forms.BooleanField(required=False)


@protected
@require_http_methods(["GET","POST"])
def edit(request,pk):
    key = session_id(request)
    _,grants = editor(key,CAPS)
    item = Material.objects.filter(pk=pk).first()
    if (item and item.status=="revoked") or (not item and "media.manage" not in grants):
        raise Http404
    post = request.POST if request.method=="POST" else None
    action = post.get("action") if post is not None else None
    form = Metadata(post if action=="save" else None,initial=item.draft if item else {},
                    instance=item if action!="save" else None)
    attachment = Attachment(post if action=="attach" else None)
    errors = []
    if post is not None and (action!="save" or form.is_valid()) and (action!="attach" or attachment.is_valid()):
        try:
            decision = Decision(post)
            if not decision.is_valid():
                raise ValidationError("Проверьте версию и источник.")
            values = decision.cleaned_data
            change(key,pk,values["generation"],action,post,confirmed=values["confirm"],source_id=values["source"])
            if action=="revoke":
                return redirect("cms_library")
            return redirect("cms_material",pk=pk)
        except ValidationError as error:
            errors = error.messages
    sources = [(s,link(s)) for s in item.sources.all()] if item else []
    return render(request,"cms/material.html",dict(form=form,attachment=attachment,item=item,sources=sources,
        edit="media.manage" in grants,publish="media.publish" in grants,errors=errors),
        status=400 if post is not None else 200)


@protected
@require_http_methods(["GET","POST"])
def channels(request, pk=None):
    from . import ingest
    key = session_id(request)
    editor(key,["media.publish"])
    post = request.POST if request.method=="POST" else None
    if pk is None:
        form = ingest.Configuration(post)
        if form.is_valid():
            try:
                item = ingest.configure(key,post)
                return redirect("cms_channel",pk=item.pk)
            except ValidationError as error:
                form.add_error(None,error)
        rows = ingest.Channel.objects.order_by("provider","identifier")
        return render(request,"cms/channels.html",dict(form=form,page=Paginator(rows,20).get_page(request.GET.get("page"))),
                      status=400 if post is not None else 200)
    if pk>2**63-1:
        raise Http404
    item = get_object_or_404(ingest.Channel,pk=pk)
    action = post.get("action") if post is not None else None
    form = ingest.Batch(post if action=="preview" else None)
    context = dict(item=item,form=form,last=item.channelaudit_set.order_by("-version").first())
    try:
        if form.is_valid():
            report,token = ingest.preview(key,item,form.cleaned_data["payload"])
            context.update(report=report,token=token)
        elif post is not None and action!="preview":
            decision = Decision(post)
            if not decision.is_valid():
                raise ValidationError("Проверьте версию канала.")
            ingest.commit(key,pk,decision.cleaned_data["generation"],action,decision.cleaned_data["confirm"],
                          post.get("token",""))
            return redirect("cms_channel",pk=pk)
    except ValidationError as error:
        context["errors"] = error.messages
    return render(request,"cms/channel.html",context,status=400 if form.errors or context.get("errors") else 200)
