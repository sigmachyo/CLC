from .card_covers import GroupUpload
from uuid import uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import render, redirect
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from . import groups
CAPS = ("groups.edit","groups.manage")
from .models import GroupTerm, HomeGroup


class Filters(forms.Form):
    district = forms.ChoiceField(label="Район", required=False)
    category = forms.ChoiceField(label="Формат", required=False)


@require_GET
def listing(request, pk=None):
    rows = groups.visible()
    if pk:
        item = rows.filter(pk=pk).first()
        return render(request, "group.html", {"card": groups.public_card(item) if item else None},
                      status=200 if item else 404)
    form = Filters(request.GET)
    for field in ("district","category"):
        terms = GroupTerm.objects.filter(pk__in=rows.values(field+"_id")).values_list("pk","name")
        form.fields[field].choices = [("", "Все"), *terms]
    if form.is_valid():
        rows = rows.filter(**{k+"_id":v for k,v in form.cleaned_data.items() if v})
    else:
        rows = rows.none()
    page = Paginator(rows, 12).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "groups.html", dict(form=form, page=page, query=query.urlencode(),
                  cards=[groups.public_card(row) for row in page]), status=200 if form.is_valid() else 400)


@protected
@require_http_methods(["GET","POST"])
def dashboard(request):
    key = session_id(request)
    _, grants = editor(key, CAPS)
    form = groups.Term(request.POST if request.method=="POST" else None)
    if form.is_valid():
        try:
            groups.add_term(key, request.POST)
            return redirect("cms_groups")
        except ValidationError as error:
            form.add_error(None,error)
    rows = HomeGroup.objects.exclude(status="withdrawn").select_related("fallback").order_by("title","pk")
    review = request.GET.get("review")=="1"
    if review:
        from django.db.models import Q
        rows = rows.filter(Q(verified_at__lte=groups.cutoff()) | Q(fallback__approved=False) |
                           Q(contact__approved=False), status="published")
    return render(request,"cms/groups.html",dict(form=form, page=Paginator(rows,20).get_page(request.GET.get("page")),
        review=review, new=uuid4(), edit="groups.edit" in grants, publish="groups.manage" in grants),
        status=400 if form.errors else 200)


@protected
@require_http_methods(["GET","POST"])
def edit(request, pk):
    key = session_id(request)
    _, grants = editor(key, CAPS)
    item = HomeGroup.objects.filter(pk=pk).exclude(status="withdrawn").first()
    if not item and ("groups.edit" not in grants or HomeGroup.objects.filter(pk=pk).exists()):
        raise Http404
    post = request.POST if request.method=="POST" else None
    action = post.get("action") if post is not None else None
    initial = {}
    preview = None
    if item:
        initial = item.draft or {k:getattr(item,k) for k in groups.Card.base_fields}
        if initial["availability"]=="paused":
            initial["availability"]="check"
        if item.draft:
            saved = groups.Card(item.draft)
            if saved.is_valid():
                preview = groups.public_card(HomeGroup(pk=pk, verified_at=groups.timezone.now(), **saved.cleaned_data))
    form = groups.Card(post if action=="save" else None, initial=initial)
    errors = []
    if post is not None and (action!="save" or form.is_valid()):
        try:
            raw = post.get("generation","")
            if not raw.isascii() or not raw.isdigit() or len(raw)>10:
                raise ValidationError("Проверьте номер версии.")
            groups.change(key,pk,int(raw),action,post,confirmed=post.get("confirm")=="on")
            if action=="withdraw":
                return redirect("cms_groups")
            return redirect("cms_group",pk=pk)
        except ValidationError as error:
            errors = error.messages
    return render(request,"cms/group.html",dict(item=item,upload=GroupUpload(),form=form,errors=errors,preview=preview,
        edit="groups.edit" in grants, publish="groups.manage" in grants,
        actions=groups.actions(item) if item else {}),status=400 if post is not None else 200)
