"""Public group cards. No private addresses, participation records or registration."""
import re
from datetime import timedelta

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.editorial import editor
from .models import ContactPoint, GroupAudit, GroupTerm, HomeGroup

DAYS = ("Понедельник","Вторник","Среда","Четверг","Пятница","Суббота","Воскресенье")
ACTIONS = {"publish":"Опубликовать черновик", "pause":"Приостановить приём", "resume":"Возобновить приём",
           "verify":"Подтвердить актуальность", "hide":"Скрыть", "archive":"В архив", "withdraw":"Отозвать права"}


def cutoff(grace=False):
    return timezone.now()-timedelta(days=settings.GROUP_REVIEW_DAYS + (settings.GROUP_GRACE_DAYS if grace else 0))


def public_text(value):
    if re.search(r"@|://|www\.|t\.me/|vk\.com/|(?:\d[ ().+-]*){7}|\b(?:ул(?:ица)?|кв(?:артира)?|подъезд)\b", value, re.I):
        raise ValidationError("Не указывайте частные адреса, контакты и ссылки.")


def contacts():
    return ContactPoint.objects.filter(approved=True, verified_at__isnull=False, withdrawn_at=None).order_by("position","pk")


class ContactChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.label} · {obj.value}"


class Card(forms.Form):
    title = forms.CharField(label="Название", max_length=100, validators=[public_text])
    district = forms.ModelChoiceField(label="Район", queryset=GroupTerm.objects.filter(kind="district"))
    category = forms.ModelChoiceField(label="Формат", queryset=GroupTerm.objects.filter(kind="format"), required=False)
    summary = forms.CharField(label="Коротко о встречах", max_length=350, required=False, validators=[public_text],
                              widget=forms.Textarea(attrs={"rows":3}))
    weekday = forms.TypedChoiceField(label="День", coerce=int, empty_value=None, required=False,
                                     choices=[("", "По договорённости"), *enumerate(DAYS,1)])
    clock = forms.TimeField(label="Время Красноярска", required=False,
                            widget=forms.TimeInput(format="%H:%M", attrs={"type":"time"}))
    fallback = ContactChoice(label="Общий контакт церкви", queryset=contacts())
    contact = ContactChoice(label="Дополнительный контакт церкви", queryset=contacts(), required=False)
    youth = forms.BooleanField(label="Обращение через взрослого законного представителя", required=False)
    availability = forms.ChoiceField(label="Приём", choices=HomeGroup._meta.get_field("availability").choices[:2])

    def clean(self):
        data = super().clean()
        if bool(data.get("weekday")) != bool(data.get("clock")):
            raise ValidationError("Укажите день и время вместе или оставьте оба поля пустыми.")
        return data

    def snapshot(self):
        return {key: value.pk if hasattr(value, "pk") else str(value) if key == "clock" and value else value
                for key, value in self.cleaned_data.items()}


class Term(forms.Form):
    kind = forms.ChoiceField(label="Справочник", choices=[("district","Район"),("format","Формат")])
    name = forms.CharField(label="Название", max_length=70, validators=[public_text])


@transaction.atomic
def add_term(key, data):
    session, _ = editor(key, ["groups.manage"], write=True)
    form = Term(data)
    if not form.is_valid():
        raise ValidationError("Проверьте название.")
    try:
        return GroupTerm.objects.create(**form.cleaned_data, created_by=session.staff.account.public_id)
    except IntegrityError:
        raise ValidationError("Значение уже существует.")


def actions(item):
    if item.status == "withdrawn":
        return {}
    codes = []
    if item.draft:
        codes.insert(0,"publish")
    if item.status == "published":
        codes.extend(["resume" if item.availability == "paused" else "pause", "verify", "hide"])
    if item.status != "archived":
        codes.append("archive")
    codes.append("withdraw")
    return {code:ACTIONS[code] for code in codes}


def change(key, pk, version, action, data=None, *, confirmed=False):
    verified = None
    if action == "publish":
        from apps.content.covers import readable
        editor(key, ["groups.manage"])
        current = HomeGroup.objects.select_related("draft_cover").filter(pk=pk,generation=version).first()
        if current and readable(current.draft_cover):
            verified = current.draft_cover_id
    return _change(key, pk, version, action, data, confirmed, verified)


@transaction.atomic
def _change(key, pk, version, action, data, confirmed, verified):
    session, _ = editor(key, ["groups.edit" if action=="save" else "groups.manage"], write=True)
    item = HomeGroup.objects.select_for_update().filter(pk=pk).first()
    if (item and (item.generation != version or item.status=="withdrawn")) or (
            not item and (version or action!="save")):
        raise ValidationError("Карточка изменилась или недоступна. Обновите страницу.")
    if action != "save" and (not confirmed or action not in actions(item)):
        raise ValidationError("Проверьте действие и подтвердите его.")
    if action in ("save","publish"):
        form = Card(data if action=="save" else item.draft)
        if not form.is_valid():
            raise ValidationError("Проверьте черновик и действующие контакты.")
        if not item:
            item = HomeGroup(pk=pk, **form.cleaned_data)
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
                if field != "availability" or item.availability != "paused":
                    setattr(item, field, value)
            item.draft = {}
            item.status = "published"
    elif action=="withdraw":
        item.title = item.summary = ""
        item.contact = item.category = item.weekday = item.clock = None
        item.draft = {}
        item.cover = item.draft_cover = None
        item.status = "withdrawn"
    elif action in ("hide","archive"):
        item.status = "hidden" if action=="hide" else "archived"
    elif action in ("pause","resume"):
        item.availability = "paused" if action=="pause" else "open"
    if action in ("publish","resume","verify"):
        ids = sorted({i for i in [item.fallback_id,item.contact_id] if i})
        if list(contacts().select_for_update().filter(pk__in=ids).order_by("pk").values_list("pk",flat=True)) != ids:
            raise ValidationError("Выберите действующие организационные контакты.")
        item.verified_at = timezone.now()
    item.generation += 1
    try:
        item.save(force_insert=item.generation==1)
    except IntegrityError:
        raise ValidationError("Не удалось сохранить версию. Обновите страницу.")
    GroupAudit.objects.create(group=item, generation=item.generation, action=action,
                              actor=session.staff.account.public_id)
    return item


def visible():
    return HomeGroup.objects.filter(status="published", availability__in=["open","check"],
        fallback__approved=True, fallback__withdrawn_at=None, fallback__verified_at__isnull=False
        ).select_related("cover","district","category","contact","fallback").order_by("district__name","title","pk")


def public_card(item):
    fresh = item.verified_at > cutoff(True) and item.availability=="open"
    direct = item.contact
    if not fresh or not direct or not direct.approved or direct.withdrawn_at or not direct.verified_at or direct==item.fallback:
        direct = None
    return dict(pk=item.pk, cover=item.cover, title=item.title, district=item.district.name, category=item.category.name if item.category else "",
                summary=item.summary, youth=item.youth, fallback=item.fallback, contact=direct, accepting=fresh,
                weekday=DAYS[item.weekday-1] if fresh and item.weekday else "", clock=item.clock if fresh else None)
