from django import forms
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import render, redirect
from django.views.decorators.http import require_http_methods, require_GET

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from .editorial import change, CAPS, snapshot, HOME_SECTIONS, home_defaults, ordered_home_blocks
from .models import Page, PageBlock, PageSchedule, PageAudit
from .views import info_context


class DraftForm(forms.Form):
    generation = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    title = forms.CharField(label="Заголовок страницы", max_length=200)
    body = forms.CharField(label="Вводный текст", max_length=30000, required=False,
                           widget=forms.Textarea(attrs={"rows": 5}))


class BlockForm(forms.Form):
    kind = forms.ChoiceField(label="Вид блока", choices=[("", "Выберите вид"), *((k,v) for k,v in PageBlock.Kind.choices if k not in HOME_SECTIONS)])
    heading = forms.CharField(label="Заголовок, вопрос или подпись ссылки", max_length=140)
    text = forms.CharField(label="Текст или ответ", max_length=3000, required=False,
                           widget=forms.Textarea(attrs={"rows": 3}))
    hidden = forms.BooleanField(label="Скрыть блок", required=False)


Blocks = forms.formset_factory(BlockForm, extra=1, max_num=12, absolute_max=12, validate_max=True,
                              can_order=True, can_delete=True)


class HomeBlock(BlockForm):
    kind=forms.ChoiceField(choices=list(HOME_SECTIONS.items()),widget=forms.HiddenInput)
    heading=forms.CharField(label="Заголовок раздела",max_length=140)
    text=forms.CharField(label="Описание",max_length=350,required=False,widget=forms.Textarea(attrs={"rows":3}))


HomeBlocks=forms.formset_factory(HomeBlock,extra=0,min_num=5,max_num=5,absolute_max=5,
    validate_min=True,validate_max=True,can_order=True)


class Decision(forms.Form):
    generation = forms.IntegerField(min_value=0)
    version = forms.IntegerField(required=False, min_value=1)
    due = forms.DateTimeField(required=False, input_formats=["%Y-%m-%dT%H:%M"])
    confirm = forms.BooleanField(label="Подтвердите действие")


@protected
@require_GET
def index(request):
    editor(session_id(request), CAPS)
    pages = {p.code: p for p in Page.objects.select_related("published_revision")}
    return render(request, "cms/pages.html", {"items": [(code, title, pages.get(code))
                                                        for code, title in Page.Code.choices]})


@protected
@require_http_methods(["GET", "POST"])
def page(request, code):
    if code not in Page.Code.values:
        raise Http404
    key = session_id(request)
    _, grants = editor(key, CAPS)
    item = Page.objects.select_related("published_revision").filter(code=code).first()
    draft = item.revisions.filter(working=True).first() if item else None
    schedule = PageSchedule.objects.select_related("revision").filter(page=item).first() if item else None
    base = draft or (schedule.revision if schedule else item.published_revision if item else None)
    data = snapshot(base) if base else {"title": Page.Code(code).label, "body": "", "blocks": []}
    if code=="home" and not base:
        data=home_defaults()
    generation = item.generation if item else 0
    operation = request.POST.get("action") if request.method == "POST" else None
    posted = request.POST if operation == "save" else None
    form = DraftForm(posted, initial={**data, "generation": generation})
    if code=="alpha":
        from apps.events.models import Event
        form.fields["alpha_event_id"]=forms.ModelChoiceField(label="Ближайший набор",
            queryset=Event.objects.filter(status="published").order_by("title","pk"),
            required=False,empty_label="Без привязки к мероприятию")
        form.fields["alpha_event_id"].label_from_instance=lambda event: f"{event.title} ({event.slug})"
    if code=="home":
        form.fields["title"].label="Заголовок приглашения (до 100 знаков)"
        form.fields["body"].label="Приглашение без эфира и баннера (до 350 знаков)"
        blocks=HomeBlocks(posted,initial=ordered_home_blocks(data["blocks"]),prefix="blocks")
    else:
        blocks=Blocks(posted, initial=data["blocks"], prefix="blocks")
    for block in blocks:
        block.fields["ORDER"].label = "Порядок"
        if code=="home":
            block.fields["ORDER"].disabled = True
            block.fields["ORDER"].widget = forms.HiddenInput()
            block.section=HOME_SECTIONS.get(block.initial.get("kind"))
            if block.initial.get("kind")!="welcome":
                block.fields["text"].widget=forms.HiddenInput()
        else:
            block.fields["DELETE"].label = "Удалить из черновика"
    errors = []
    if request.method == "POST":
        try:
            if operation == "save":
                if form.is_valid() and blocks.is_valid():
                    payload = dict(form.cleaned_data)
                    expected = payload.pop("generation")
                    event=payload.pop("alpha_event_id",None)
                    if event:
                        payload["alpha_event_id"]=event.pk
                    payload["blocks"] = [
                        dict(position=i, **{k: row.cleaned_data[k] for k in BlockForm.base_fields})
                        for i, row in enumerate(blocks.ordered_forms, 1)]
                    change(key, code, expected, operation, data=payload)
                    return redirect("cms_page", code=code)
                errors = ["Проверьте выделенные поля."]
            else:
                decision = Decision(request.POST)
                if decision.is_valid():
                    values = dict(decision.cleaned_data)
                    values.pop("confirm")
                    change(key, code, action=operation, **values)
                    return redirect("cms_page", code=code)
                errors = ["Подтвердите действие и проверьте дату и версию."]
        except ValidationError as exc:
            errors = exc.messages
    history = []
    if item:
        query = item.revisions.filter(working=False, pageschedule__isnull=True)
        if "before" in request.GET:
            before = request.GET["before"]
            if not before.isascii() or not before.isdigit() or len(before) > 10:
                raise Http404
            query = query.filter(version_number__lt=int(before))
        history = list(query.defer("body").order_by("-version_number")[:26])
        pending = [row.pk for row in history if not row.published_at]
        actions = dict(PageAudit.objects.filter(revision_id__in=pending, action__in=["blocked", "cancel"])
                       .order_by("pk").values_list("revision_id", "action"))
        for row in history:
            row.blocked = actions.get(row.pk) == "blocked"
    return render(request, "cms/page.html", {
        "code": code, "label": Page.Code(code).label, "page": item, "generation": generation,
        "edit": "content.edit" in grants, "publish": "content.publish" in grants,
        "draft": draft, "schedule": schedule, "form": form, "blocks": blocks, "errors": errors,
        "history": history[:25], "before": history[24].version_number if len(history) > 25 else None}, status=400 if errors else 200)


@protected
@require_GET
def preview(request, code, version):
    from django.shortcuts import get_object_or_404
    from .models import PageRevision
    editor(session_id(request), CAPS)
    revision = get_object_or_404(PageRevision, page__code=code, version_number=version)
    previous = PageRevision.objects.filter(page_id=revision.page_id, published_at__isnull=False,
                                            version_number__lt=version).order_by("-version_number").first()
    changes = []
    if previous:
        older, selected = snapshot(previous), snapshot(revision)
        changes = [label for field, label in (("title", "заголовок"), ("body", "вводный текст"), ("blocks", "блоки"), ("alpha_event_id","набор"))
                   if older.get(field) != selected.get(field)]
    if code=="home":
        from .views import home_context
        return render(request,"home.html",dict(home_context(revision),preview=True,revision=revision,
            phone=request.GET.get("size")=="phone",previous=previous,changes=changes))
    return render(request, "info.html", {**info_context(code, revision), "preview": True,
                                         "previous": previous, "changes": changes,
                                         "phone": request.GET.get("size") == "phone"})
