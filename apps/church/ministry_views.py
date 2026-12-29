from apps.content.covers import Upload
from uuid import uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from . import ministries
CAPS = ("ministry.edit","ministry.manage")
from .models import Ministry, MinistryDirection


class Filter(forms.Form):
    direction = forms.ChoiceField(label="Направление", required=False)
    q = forms.CharField(label="Название", max_length=80, required=False)


@require_GET
def listing(request, pk=None):
    rows = ministries.visible()
    if pk:
        item = get_object_or_404(rows, pk=pk)
        return render(request,"ministry.html",{"card":ministries.details(item),"item":item})
    form = Filter(request.GET)
    directions = MinistryDirection.objects.filter(pk__in=rows.values("direction_id"))
    form.fields["direction"].choices = [("", "Все"), *directions.values_list("pk","title")]
    if form.is_valid():
        if form.cleaned_data["direction"]:
            rows = rows.filter(direction_id=form.cleaned_data["direction"])
        if form.cleaned_data["q"]:
            rows = rows.filter(title__icontains=form.cleaned_data["q"])
    else:
        rows = rows.none()
    page = Paginator(rows,12).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page",None)
    return render(request,"ministries.html",dict(form=form,page=page,query=query.urlencode()),
                  status=200 if form.is_valid() else 400)


@protected
@require_http_methods(["GET","POST"])
def dashboard(request):
    key = session_id(request)
    _, grants = editor(key,CAPS)
    form = ministries.Direction(request.POST if request.method=="POST" else None)
    if form.is_valid():
        try:
            ministries.add_direction(key,request.POST)
            return redirect("cms_ministries")
        except ValidationError as error:
            form.add_error(None,error)
    rows = Ministry.objects.exclude(status="withdrawn").select_related("direction")
    review = request.GET.get("review")=="1"
    if review:
        rows = rows.filter(Q(verified_at__lte=ministries.cutoff()) | Q(contact__approved=False) |
            (Q(event__isnull=False) & ~Q(event__status="published")), status="published")
    return render(request,"cms/ministries.html",dict(form=form,page=Paginator(rows,20).get_page(request.GET.get("page")),
        review=review,new=uuid4(),edit="ministry.edit" in grants,publish="ministry.manage" in grants),
        status=400 if form.errors else 200)


@protected
@require_http_methods(["GET","POST"])
def edit(request, pk):
    key = session_id(request)
    _, grants = editor(key,CAPS)
    item = Ministry.objects.filter(pk=pk).first()
    if (item and item.status=="withdrawn") or (not item and "ministry.edit" not in grants):
        raise Http404
    post = request.POST if request.method=="POST" else None
    action = post.get("action") if post is not None else None
    preview = None
    if item and item.draft:
        saved = ministries.Card(item.draft)
        if saved.is_valid():
            candidate = saved.save(commit=False)
            candidate.verified_at = timezone.now()
            candidate.paused = item.paused
            preview = ministries.details(candidate)
    form = ministries.Card(post if action=="save" else None, initial=item.draft if item else {},
                           instance=item if action!="save" else None)
    errors = []
    if post is not None and (action!="save" or form.is_valid()):
        try:
            raw = post.get("generation","")
            if not raw.isascii() or not raw.isdigit() or len(raw)>10:
                raise ValidationError("Проверьте номер версии.")
            ministries.change(key,pk,int(raw),action,post,confirmed=post.get("confirm")=="on")
            if action=="withdraw":
                return redirect("cms_ministries")
            return redirect("cms_ministry",pk=pk)
        except ValidationError as error:
            errors = error.messages
    return render(request,"cms/ministry.html",dict(item=item,upload=Upload(),form=form,errors=errors,preview=preview,
        edit="ministry.edit" in grants,publish="ministry.manage" in grants,
        actions=ministries.actions(item) if item else {}),status=400 if post is not None else 200)
