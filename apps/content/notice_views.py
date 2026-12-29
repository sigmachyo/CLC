from uuid import uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from datetime import timedelta
from apps.events.resolver import virtual, order
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from apps.events.services import upcoming
from .editorial import CAPS
from .covers import Upload
from .models import Announcement, AnnouncementRevision, Page
from .notices import mutate, values
from .services import active_announcements


def option(row):
    return str(row.pk) if row.pk else f"{row.event_id}:{row.slot_key}:{row.nominal_local_date}"


def date_field(label, required=True):
    return forms.DateTimeField(label=label, required=required, input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}))


class NoticeForm(forms.Form):
    generation = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    token = forms.UUIDField(widget=forms.HiddenInput)
    occurrence = forms.ChoiceField(label="Связать с проведением", required=False)
    title = forms.CharField(label="Заголовок", max_length=200, required=False)
    summary = forms.CharField(label="Описание", max_length=3000, required=False,
                              widget=forms.Textarea(attrs={"rows": 4}))
    destination = forms.ChoiceField(label="Кнопка на странице объявления", required=False,
        choices=[("", "Без кнопки"), *Page.Code.choices, ("events", "Мероприятия")])
    show_from = date_field("Начало показа по Красноярску")
    show_until = date_field("Снять с показа по Красноярску", False)
    featured = forms.BooleanField(label="Показывать на первом экране", required=False)
    position = forms.IntegerField(label="Порядок показа", min_value=0, max_value=9999, initial=0,
                                  help_text="Меньшее число означает более высокий приоритет.")

    def __init__(self, *args, search="", **kwargs):
        super().__init__(*args, **kwargs)
        upcoming_rows = upcoming()
        matches = upcoming_rows.filter(event__title__icontains=search) if search else upcoming_rows
        today = timezone.localdate()
        filters = {"event__title__icontains": search} if search else {}
        now = timezone.now()
        computed = [r for r in virtual(today-timedelta(days=7), today+timedelta(days=83),
                                        filters=filters) if r.effective_end_at > now]
        rows = sorted([*matches[:50], *computed], key=order)[:50]
        selected = str(self.initial.get("occurrence") or "")
        if selected and selected not in {option(row) for row in rows}:
            original = upcoming_rows.filter(pk=selected).first()
            if original:
                rows.append(original)
        self.meetings = {option(row): row for row in rows}
        self.fields["occurrence"].choices = [("", "Самостоятельное объявление")] + [
            (key, f"{timezone.localtime(row.effective_start_at):%d.%m.%Y %H:%M} · {row.event.title}")
            for key, row in self.meetings.items()]

    def clean_occurrence(self):
        return self.meetings.get(self.cleaned_data["occurrence"])

    def clean(self):
        data = super().clean()
        if data.get("occurrence"):
            if any(data.get(k) for k in ("title", "summary", "destination")):
                self.add_error("occurrence", "Для мероприятия оставьте заголовок, описание и кнопку пустыми.")
        else:
            if not data.get("title"):
                self.add_error("title", "Введите заголовок.")
            if not data.get("show_until"):
                self.add_error("show_until", "Укажите конец показа.")
        return data


class Decision(forms.Form):
    generation = forms.IntegerField(min_value=0)
    number = forms.IntegerField(required=False, min_value=1)
    confirm = forms.BooleanField()


@protected
@require_GET
def listing(request):
    _, grants = editor(session_id(request), CAPS)
    rows = Announcement.objects.select_related("event","cover").order_by("-pk")
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    ids = [row.pk for row in page]
    live = set(active_announcements().filter(pk__in=ids).values_list("pk", flat=True))
    heads = {(v.announcement_id, v.phase): v for v in AnnouncementRevision.objects.filter(
        announcement_id__in=ids, phase__in=["draft", "scheduled"]).select_related("occurrence__event")}
    for row in page:
        draft = heads.get((row.pk, "draft"))
        schedule = heads.get((row.pk, "scheduled"))
        base = draft or schedule
        row.caption = (base.occurrence.event.title if base.occurrence_id else base.title) if base else row.display_title
        event = base.occurrence.event if base and base.occurrence_id else row.event if not base else None
        if event and event.status != "published":
            row.caption = "Недоступное мероприятие"
        row.has_draft = bool(draft)
        row.planned = schedule.show_from if schedule else None
        row.visible = row.pk in live
    return render(request, "cms/notices.html", {"page": page, "edit": "content.edit" in grants})


@protected
@require_http_methods(["GET", "POST"])
def edit(request, slug=None):
    key = session_id(request)
    _, grants = editor(key, CAPS if slug else ["content.edit"])
    item = get_object_or_404(Announcement, slug=slug) if slug else None
    draft = item.versions.filter(phase="draft").first() if item else None
    schedule = item.versions.filter(phase="scheduled").first() if item else None
    base = draft or schedule or item
    initial = values(base) if base else {"show_from": timezone.localtime()}
    initial.update(generation=item.generation if item else 0, token=uuid4(),
                   occurrence=initial.pop("occurrence_id", None))
    action = request.POST.get("action")
    search = request.GET.get("meeting", "").strip()[:100]
    form = NoticeForm(request.POST if action == "save" else None, initial=initial, search=search)
    errors = []
    if request.method == "POST":
        try:
            if action == "save" and form.is_valid():
                data = form.cleaned_data.copy()
                token, generation = data.pop("token"), data.pop("generation")
                meeting = data.pop("occurrence")
                data["occurrence_id"] = meeting.pk if meeting else None
                saved = mutate(key, slug or token.hex, generation, "save", data=data, meeting=meeting)
                return redirect("cms_notice", slug=saved.slug)
            decision = Decision(request.POST)
            if action in ("release", "restore", "hide", "cancel") and item and decision.is_valid():
                mutate(key, slug, decision.cleaned_data["generation"], action, number=decision.cleaned_data["number"])
                return redirect("cms_notice", slug=slug)
            errors = ["Проверьте поля и подтвердите действие."]
        except ValidationError as exc:
            errors = exc.messages
    history = None
    if item:
        history = Paginator(item.versions.exclude(phase__in=["draft", "scheduled"])
                            .select_related("cover").defer("summary").order_by("-number"), 20).get_page(request.GET.get("page"))
    return render(request, "cms/notice.html", {
        "upload": Upload(),
        "form": form, "search": search, "errors": errors, "item": item, "draft": draft, "schedule": schedule,
        "edit": "content.edit" in grants, "publish": "content.publish" in grants, "history": history,
        "visible": item and active_announcements().filter(pk=item.pk).exists(),
    }, status=400 if errors else 200)


@protected
@require_GET
def preview(request, slug, number):
    editor(session_id(request), CAPS)
    item = get_object_or_404(Announcement, slug=slug)
    revision = get_object_or_404(item.versions, number=number)
    item.cover = revision.cover
    item.preview_number = number
    meeting = upcoming().filter(pk=revision.occurrence_id).first() if revision.occurrence_id else None
    if meeting:
        item.event = meeting.event
        item.occurrence = meeting
    else:
        item.event = item.occurrence = None
    item.title, item.summary, item.destination = revision.title, revision.summary, revision.destination
    return render(request, "cms/notice_preview.html", {"item": item, "revision": revision,
        "unavailable": bool(revision.occurrence_id and not meeting), "phone": request.GET.get("size") == "phone"})
