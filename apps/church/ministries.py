"""Public ministry information and approved ways to help. No applications."""
from datetime import timedelta

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.editorial import editor
from apps.events.models import Event
from apps.events.services import upcoming
from apps.events.resolver import upcoming_virtual, order
from .groups import ContactChoice, contacts, public_text, ACTIONS
from .models import Ministry, MinistryAudit, MinistryDirection


def cutoff(grace=False):
    return timezone.now() - timedelta(days=settings.MINISTRY_REVIEW_DAYS +
                                      (settings.MINISTRY_GRACE_DAYS if grace else 0))


class Direction(forms.Form):
    title = forms.CharField(label="Новое направление", max_length=80, validators=[public_text])


class Card(forms.ModelForm):
    contact = ContactChoice(label="Контакт церкви", queryset=contacts(), required=False)
    event = forms.ModelChoiceField(label="Публичное мероприятие или серия", required=False,
                                    queryset=Event.objects.filter(status="published").order_by("title"))

    class Meta:
        model = Ministry
        fields = ("title", "direction", "summary", "description", "participation", "instructions",
                  "contact", "note", "event")
        labels = dict(title="Название", direction="Направление", summary="Коротко о служении",
                      description="Подробности", participation="Способ участия", instructions="Как участвовать",
                      note="Общее расписание без конкретных дат")
        widgets = {name: forms.Textarea(attrs={"rows":3}) for name in ("summary","description","instructions")}

    def clean(self):
        data = super().clean()
        for name in ("title", "summary", "description", "instructions", "note"):
            if data.get(name):
                try:
                    public_text(data[name])
                except ValidationError as error:
                    self.add_error(name, error)
        if data.get("note") and data.get("event"):
            self.add_error("note", "Выберите текст или мероприятие.")
        if data.get("participation") == "team" and not data.get("contact"):
            self.add_error("contact", "Для помощи команде нужен проверенный контакт.")
        if data.get("participation") == "visit" and not (data.get("event") or data.get("instructions")):
            self.add_error("instructions", "Укажите способ участия или выберите мероприятие.")
        return data

    def snapshot(self):
        return {k: getattr(v, "pk", v) for k,v in self.cleaned_data.items()}


@transaction.atomic
def add_direction(key, data):
    session, _ = editor(key, ["ministry.manage"], write=True)
    form = Direction(data)
    if not form.is_valid():
        raise ValidationError("Проверьте название.")
    try:
        return MinistryDirection.objects.create(**form.cleaned_data, created_by=session.staff.account.public_id)
    except IntegrityError:
        raise ValidationError("Направление уже существует.")


def actions(item):
    if item.status == "withdrawn":
        return {}
    codes = ["publish"] if item.draft else []
    if item.status == "published":
        codes.extend(["resume" if item.paused else "pause", "verify", "hide"])
    if item.status != "archived":
        codes.append("archive")
    return {code:ACTIONS[code] for code in codes + ["withdraw"]}


def change(key, pk, version, action, data=None, *, confirmed=False):
    verified = None
    if action == "publish":
        from apps.content.covers import readable
        editor(key, ["ministry.manage"])
        current = Ministry.objects.select_related("draft_cover").filter(pk=pk,generation=version).first()
        if current and readable(current.draft_cover):
            verified = current.draft_cover_id
    return _change(key, pk, version, action, data, confirmed, verified)


@transaction.atomic
def _change(key, pk, version, action, data, confirmed, verified):
    session, _ = editor(key, ["ministry.edit" if action=="save" else "ministry.manage"], write=True)
    item = Ministry.objects.select_for_update().filter(pk=pk).first()
    if (item and (item.generation != version or item.status=="withdrawn")) or (
            not item and (version or action!="save")):
        raise ValidationError("Карточка изменилась или недоступна. Обновите страницу.")
    if action != "save" and (not confirmed or action not in actions(item)):
        raise ValidationError("Проверьте действие и подтвердите его.")
    if action in ("save","publish"):
        form = Card(data if action=="save" else item.draft)
        if not form.is_valid():
            raise ValidationError("Проверьте сведения, контакты и мероприятие.")
        if not item:
            item = form.save(commit=False)
            item.pk = pk
        if action=="save":
            if not item.draft:
                item.draft_cover_id = item.cover_id
            item.draft = form.snapshot()
        else:
            if item.draft_cover_id and (item.draft_cover_id != verified or not item.draft_cover.available):
                raise ValidationError("Уберите или замените недоступную обложку.")
            item.cover_id = item.draft_cover_id
            item.draft_cover = None
            for field, value in form.cleaned_data.items():
                setattr(item, field, value)
            item.status = "published"
            item.draft = {}
    elif action=="withdraw":
        item.title = item.summary = item.description = item.instructions = item.note = ""
        item.contact = item.direction = item.event = None
        item.draft = {}
        item.cover = item.draft_cover = None
        item.status = "withdrawn"
    elif action in ("hide","archive"):
        item.status = "hidden" if action=="hide" else "archived"
    elif action in ("pause","resume"):
        item.paused = action=="pause"
    if action in ("publish","resume","verify"):
        if item.contact_id and not contacts().select_for_update().filter(pk=item.contact_id).exists():
            raise ValidationError("Выберите действующий организационный контакт.")
        if item.event_id and not Event.objects.select_for_update().filter(pk=item.event_id,status="published").exists():
            raise ValidationError("Мероприятие недоступно.")
        item.verified_at = timezone.now()
    item.generation += 1
    try:
        item.save(force_insert=item._state.adding)
    except IntegrityError:
        raise ValidationError("Не удалось сохранить версию. Обновите страницу.")
    MinistryAudit.objects.create(ministry=item, generation=item.generation, action=action,
                                 actor=session.staff.account.public_id)
    return item


def visible():
    return Ministry.objects.filter(status="published").select_related("direction","contact","event","cover")


def details(item):
    fresh = item.verified_at > cutoff(True)
    contact = item.contact
    if not fresh or not contact or not contact.approved or contact.withdrawn_at or not contact.verified_at:
        contact = None
    meeting = None
    if item.event_id and item.event.status=="published":
        now = timezone.now()
        stored = upcoming(now).filter(event_id=item.event_id).first()
        computed = upcoming_virtual(now, event_id=item.event_id) if item.event.kind=="recurring" else []
        meeting = min(([stored] if stored else []) + computed, key=order, default=None)
    mode = item.participation if fresh and not item.paused else "info"
    if mode=="team" and not contact:
        mode = "info"
    return dict(title=item.title, summary=item.summary, description=item.description, direction=item.direction,
        mode=mode, contact=contact if not item.paused else None, meeting=meeting,
        instructions=item.instructions if mode!="info" else "", note=item.note if fresh else "")
