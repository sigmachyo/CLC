from uuid import uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from .models import Material
from .services import visible, current, link, Metadata, Attachment, CAPS, change


@require_GET
def listing(request,kind=""):
    kind = kind or request.GET.get("kind","")
    if kind and kind not in Material.Kind.values:
        raise Http404
    rows = visible()
    if kind:
        rows = rows.filter(kind=kind)
    return render(request,"library.html",dict(page=Paginator(rows,12).get_page(request.GET.get("page")),
                                              kind=kind,kinds=Material.Kind.choices))


@require_GET
def detail(request,pk):
    item = get_object_or_404(visible(),pk=pk)
    sources = [(s.get_provider_display(),link(s)) for s in current().filter(material=item) if link(s)]
    if not sources:
        raise Http404
    return render(request,"material.html",dict(item=item,sources=sources))


@protected
@require_GET
def dashboard(request):
    _,grants = editor(session_id(request),CAPS)
    rows = Material.objects.exclude(status="revoked").order_by("title","pk")
    if request.GET.get("review")=="1":
        rows = rows.exclude(pk__in=visible().values("pk"))
    return render(request,"cms/library.html",dict(page=Paginator(rows,20).get_page(request.GET.get("page")),
        edit="media.manage" in grants,new=uuid4(),review=request.GET.get("review")=="1"))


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
