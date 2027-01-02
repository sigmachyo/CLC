from uuid import uuid4
from datetime import timedelta
from .resolver import upcoming_virtual, virtual, order

from django import forms
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from apps.church.models import Location
from . import exceptions
from .editorial import allowed_events, mutate, CAPS, COPY, TIMES, fields
from .models import Event, EventCategory, EventRevision, EventOccurrence


def date_input(label):
    return forms.DateTimeField(label=label, required=False, input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}))


def locations():
    return Location.objects.filter(approved=True, verified_at__isnull=False, withdrawn_at=None).order_by("name")


class EventForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    generation = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    title = forms.CharField(label="Название", max_length=200, required=False)
    summary = forms.CharField(label="Коротко для карточки", max_length=1000, required=False,
                              widget=forms.Textarea(attrs={"rows": 2}))
    description = forms.CharField(label="Описание", max_length=20000, required=False,
                                  widget=forms.Textarea(attrs={"rows": 5}))
    category_id = forms.ModelChoiceField(label="Категория", queryset=EventCategory.objects.filter(enabled=True),
                                         required=False, empty_label="Без категории")
    is_main_service = forms.BooleanField(label="Основное богослужение", required=False)
    starts_at = date_input("Начало по Красноярску")
    ends_at = date_input("Окончание первой встречи")
    interval_weeks = forms.TypedChoiceField(label="Повтор", coerce=int, required=False, empty_value=None,
        choices=[("", "Один раз"), (1, "Каждую неделю")])
    default_location_id = forms.ModelChoiceField(label="Место", queryset=locations(), required=False,
                                                 empty_label="Не выбрано")
    online_description = forms.CharField(label="Как участвовать онлайн", required=False, max_length=300)
    registration_mode = forms.ChoiceField(label="Условия", choices=Event.RegistrationMode.choices,
        help_text="Для тестовой записи настройте условия конкретной встречи после публикации.")
    show_in_calendar = forms.BooleanField(label="В афише", required=False, initial=True)
    show_on_home = forms.BooleanField(label="На главной", required=False)

    def __init__(self, *args, fixed=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not fixed and self.initial.get("interval_weeks") not in (None, 1):
            previous = self.initial["interval_weeks"]
            self.fields["interval_weeks"].choices = [
                *self.fields["interval_weeks"].choices, (previous, f"Сохранить прежний интервал в неделях — {previous}")
            ]
        if fixed:
            for field in TIMES:
                self.fields[field].disabled = True
                self.initial[field] = None

    def clean(self):
        data = super().clean()
        for name in ("category_id", "default_location_id"):
            if data.get(name):
                data[name] = data[name].pk
        if data.get("starts_at") and data.get("ends_at") and data["ends_at"] <= data["starts_at"]:
            self.add_error("ends_at", "Окончание должно быть позже начала.")
        return data


class Decision(forms.Form):
    number = forms.IntegerField(required=False, min_value=1)
    generation = forms.IntegerField(min_value=0)
    confirm = forms.BooleanField()
    due = date_input("Отложить до")


@protected
@require_GET
def listing(request):
    rows, create = allowed_events(session_id(request))
    now = timezone.now()
    meetings = EventOccurrence.objects.filter(event=OuterRef("pk"))
    future = meetings.filter(schedule_state="scheduled", effective_end_at__gt=now).order_by("effective_start_at")
    drafts = EventRevision.objects.filter(event=OuterRef("pk"), phase="draft")
    rows = rows.select_related("cover").annotate(upcoming=Subquery(future.values("effective_start_at")[:1]), has_draft=Exists(drafts),
        draft_title=Subquery(drafts.values("title")[:1]), cancelled=Exists(meetings.filter(schedule_state="cancelled")))
    query = request.GET.get("q", "").strip()[:100]
    if query:
        rows = rows.filter(Q(title__icontains=query) | Q(draft_title__icontains=query))
    filters = {"future": ("Предстоящие", Q(upcoming__isnull=False)), "repeat": ("Регулярные", Q(kind="recurring")),
        "draft": ("Черновики", Q(has_draft=True)), "cancelled": ("Отменённые", Q(cancelled=True)),
        "ended": ("Завершённые", Q(upcoming=None) & Exists(meetings.filter(effective_end_at__lte=now)))}
    selected = request.GET.get("filter", "")
    if selected in ("future", "ended"):
        ids = {row.event_id for row in upcoming_virtual(event_id__in=rows.order_by().values("pk"))}
        if selected == "future":
            filters[selected] = ("Предстоящие", Q(upcoming__isnull=False) | Q(pk__in=ids))
        else:
            rows = rows.exclude(pk__in=ids)
    if selected in filters:
        rows = rows.filter(filters[selected][1])
    page = Paginator(rows.order_by("-updated_at", "-pk"), 25).get_page(request.GET.get("page"))
    regular = [item.pk for item in page if item.kind == "recurring"]
    if regular:
        computed = {}
        for meeting in upcoming_virtual(event_id__in=regular):
            computed.setdefault(meeting.event_id, meeting.effective_start_at)
        for item in page:
            first = computed.get(item.pk)
            if first and (not item.upcoming or item.upcoming > first):
                item.upcoming = first
    return render(request, "cms/events.html", {"page": page, "create": create, "q": query,
        "filters": [(key, val[0]) for key, val in filters.items()], "selected": selected})


def get_event(key, slug):
    rows, _ = allowed_events(key)
    item = get_object_or_404(rows, slug=slug)
    _, grants = editor(key, CAPS, event_id=item.pk)
    return item, grants


@protected
@require_http_methods(["GET", "POST"])
def edit(request, slug=None):
    key = session_id(request)
    if slug:
        event, grants = get_event(key, slug)
    else:
        event = None
        _, grants = editor(key, ["event.manage"])
    draft = event.versions.filter(phase="draft").first() if event else None
    schedule = event.versions.filter(phase="scheduled").first() if event else None
    fixed = bool(event and (event.occurrences.exists() or event.recurrence_rules.exists()))
    base = draft or schedule
    initial = fields(base, COPY + TIMES) if base else fields(event) if event else {}
    if not event:
        if request.GET.get("copy"):
            source, _ = get_event(key, request.GET["copy"])
            initial = fields(source.versions.filter(phase="draft").first() or source)
            initial.update(registration_mode="none", show_on_home=False)
        elif request.GET.get("template") == "service":
            initial.update(is_main_service=True, interval_weeks=1)
    initial.update(generation=event.generation if event else 0, token=uuid4())
    action = request.POST.get("action")
    form = EventForm(request.POST if action == "save" else None, initial=initial, fixed=fixed)
    errors = []
    if request.method == "POST":
        try:
            if action == "save" and form.is_valid():
                data = form.cleaned_data.copy()
                token, generation = data.pop("token"), data.pop("generation")
                saved = mutate(key, slug or token.hex, generation, "save", data=data, create=not slug)
                return redirect("cms_event", slug=saved.slug)
            decision = Decision(request.POST)
            if action != "save" and event and decision.is_valid():
                data = decision.cleaned_data.copy()
                data.pop("confirm")
                mutate(key, slug, action=action, **data)
                return redirect("cms_event", slug=slug)
            errors = ["Проверьте поля и подтвердите действие."]
        except ValidationError as error:
            errors = error.messages
    meetings = event.occurrences.order_by("effective_start_at", "pk") if fixed else []
    if fixed and event.kind == "recurring":
        today = timezone.localdate()
        computed = virtual(today, today + timedelta(days=30), filters={"event_id": event.pk})
        dated = meetings.filter(effective_end_at__gt=timezone.now())
        meetings = sorted([*dated, *computed], key=order) + list(meetings.filter(schedule_state="postponed"))
    from django.conf import settings
    admission_access = False
    desk_ids = set()
    assignable_ids = set()
    rights = {}
    if settings.ENABLE_REGISTRATION_SANDBOX and event and event.registration_mode in ("free","paid"):
        session,rights = editor(key, [*CAPS,"registration.manage","registration.view","pricing.manage","finance.view"], event_id=event.pk)
        admission_access = "registration.manage" in rights or "registration.view" in rights
        from apps.accounts.mfa import current_grants
        from apps.registration.desk import CAPS as desk_caps
        desk_ids = set(current_grants(session.staff, timezone.now()).filter(
            capability__in=desk_caps, scope_type="occurrence", occurrence__event=event,
            occurrence__admission__ticketed=True, occurrence__admission__checkin_end__gt=timezone.now()
        ).values_list("occurrence_id", flat=True))
        if desk_ids:
            from apps.accounts import grants as delegation
            now = timezone.now()
            manager = delegation.manager(key, now)
            if manager:
                assignable_ids = set(delegation.sources(manager, now).filter(
                    capability="checkin.scan", occurrence_id__in=desk_ids, scope_type="occurrence"
                ).values_list("occurrence_id", flat=True))
    if fixed and event.kind != "recurring":
        meetings = meetings.select_related("admission")
    from apps.content.covers import Upload
    history = event.versions.select_related("cover").exclude(phase__in=["draft", "scheduled"]).order_by("-number") if event else []
    return render(request, "cms/event.html", {"event": event, "upload": Upload(), "form": form, "errors": errors,
        "draft": draft, "schedule": schedule, "fixed": fixed,
        "roster_access":"registration.view" in rights,
        "pricing_access":settings.ENABLE_FINANCE_SANDBOX and "pricing.manage" in rights,
        "payments_access":settings.ENABLE_FINANCE_SANDBOX and "finance.view" in rights,
        "desk_ids":desk_ids, "assignable_ids": assignable_ids, "admission_access":admission_access, "meetings": Paginator(meetings, 20).get_page(request.GET.get("meetings")),
        "history": Paginator(history, 20).get_page(request.GET.get("page")),
        "can_change": bool(event and (
            (event.registration_mode == "none" and ("event.cancel" in grants or {"event.manage", "event.publish"} <= grants.keys()))
            or (exceptions.paid_move(event) and {"event.manage", "event.publish", "registration.manage"} <= rights.keys()))),
        "edit": "event.manage" in grants, "publish": "event.publish" in grants},
        status=400 if errors else 200)


@protected
@require_GET
def preview(request, slug, number):
    event, _ = get_event(session_id(request), slug)
    revision = get_object_or_404(event.versions, number=number)
    event.cover = revision.cover
    event.preview_number = number
    for name in COPY:
        setattr(event, name, getattr(revision, name))
    meeting = event.occurrences.filter(effective_end_at__gt=timezone.now()).order_by("effective_start_at").first()
    if event.kind == "recurring":
        meeting = min(([meeting] if meeting else []) + upcoming_virtual(event_id=event.pk), key=order, default=None)
    if not meeting and not event.occurrences.exists() and revision.starts_at and revision.ends_at:
        meeting = EventOccurrence(event=event, effective_start_at=revision.starts_at, effective_end_at=revision.ends_at)
    if meeting:
        meeting.event = event
    return render(request, "event_detail.html", {"event": event, "occurrence": meeting,
        "preview": revision, "phone": request.GET.get("size") == "phone"})


class ExceptionForm(forms.Form):
    action = forms.ChoiceField(label="Что изменить")
    start = date_input("Новое начало по Красноярску")
    end = date_input("Новое окончание")
    location = forms.ModelChoiceField(label="Новое место", queryset=locations(), required=False,
                                     empty_label="Использовать место мероприятия")


@protected
@require_http_methods(["GET", "POST"])
def exception(request, slug, ref):
    key = session_id(request)
    event = get_object_or_404(Event, slug=slug, status="published")
    from django.http import Http404
    try:
        row = exceptions.lookup(event, ref)
    except ValidationError:
        raise Http404
    _, grants = editor(key, [*CAPS, "registration.manage"], event_id=event.pk, occurrence_id=row.pk)
    choices = [(code, label) for code, label in exceptions.ACTIONS.items()
               if (not exceptions.paid_move(event) or code == "move")
               and set(exceptions.requirements(code, event)) <= grants.keys()]
    if not choices:
        raise Http404
    initial = {"start": row.effective_start_at, "end": row.effective_end_at, "location": row.location_override_id}
    form = ExceptionForm(request.POST if request.method == "POST" and "token" not in request.POST else None,
                         initial=initial)
    form.fields["action"].choices = choices
    context = {"event": event, "row": row, "form": form}
    try:
        if request.method == "POST" and "token" in request.POST:
            if not request.POST.get("confirm"):
                raise ValidationError("Подтвердите изменение.")
            exceptions.apply(key, request.POST["token"], event.pk)
            return redirect("cms_event", slug=slug)
        if form.is_valid():
            values = form.cleaned_data.copy()
            location = values.pop("location")
            token, count = exceptions.review(key, event, ref, location=location.pk if location else None, **values)
            context.update(token=token, count=count, label=exceptions.ACTIONS[values["action"]],
                           location=location, **values)
    except ValidationError as exc:
        context["errors"] = exc.messages
    return render(request, "cms/exception.html", context, status=400 if context.get("errors") or form.errors else 200)


class SeriesForm(forms.Form):
    start = forms.DateField(label="Начиная с", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    stop = forms.DateField(label="По дату включительно", required=False,
                           widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    weeks = forms.IntegerField(widget=forms.HiddenInput, disabled=True)
    keep = forms.BooleanField(label="Сохранить привязанные встречи как исключения", required=False)


class SlotForm(forms.Form):
    key = forms.UUIDField(required=False, widget=forms.HiddenInput)
    day = forms.TypedChoiceField(label="День", coerce=int, choices=[("", "Выберите день")] + list(enumerate(
        ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"], 1)))
    clock = forms.TimeField(label="Начало", widget=forms.TimeInput(format="%H:%M:%S", attrs={"type":"time", "step":1}))
    minutes = forms.IntegerField(label="Длительность в минутах", min_value=1, max_value=10080)


SlotSet = forms.formset_factory(SlotForm, extra=14, max_num=14, absolute_max=14, can_delete=True)


@protected
@require_http_methods(["GET", "POST"])
def series_edit(request, slug):
    from . import series
    key = session_id(request)
    event = get_object_or_404(Event, slug=slug, status="published", kind="recurring", registration_mode="none")
    series.authorize(key, event)
    previous = event.recurrence_rules.order_by("-effective_from").first()
    if not previous:
        from django.http import Http404
        raise Http404
    start = max(series.local_today(), previous.effective_from) + timedelta(days=1)
    post = request.POST if request.method == "POST" and "token" not in request.POST else None
    form = SeriesForm(post, initial={"start": request.GET.get("from", start), "weeks": previous.interval_weeks,
        "stop": previous.effective_to - timedelta(days=1) if previous.effective_to else None, "keep": True})
    slots = SlotSet(post, initial=[dict(key=s.slot_key, day=s.weekday, clock=s.local_start_time,
        minutes=s.duration_seconds // 60) for s in previous.slots.order_by("weekday", "local_start_time")])
    context = dict(event=event, form=form, slots=slots)
    try:
        if request.method == "POST" and "token" in request.POST:
            if not request.POST.get("confirm"):
                raise ValidationError("Подтвердите изменение.")
            series.apply(key, event, request.POST["token"])
            return redirect("cms_event", slug=slug)
        if form.is_valid() and slots.is_valid():
            data = form.cleaned_data.copy()
            for field in ("start", "stop"):
                data[field] = str(data[field] or "")
            data["slots"] = [dict(key=str(s["key"] or ""), day=s["day"], clock=str(s["clock"]),
                                  minutes=s["minutes"]) for s in slots.cleaned_data if s and not s["DELETE"]]
            token, changed, sample = series.review(key, event, data)
            context.update(token=token, changed=changed, sample=sample, data=data)
    except ValidationError as exc:
        context["errors"] = exc.messages
    invalid = context.get("errors") or (post is not None and not context.get("token"))
    return render(request, "cms/series.html", context, status=400 if invalid else 200)
