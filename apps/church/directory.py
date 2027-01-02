from datetime import timedelta

from django.conf import settings
from django import forms
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.editorial import editor
from .models import RegionalChurch, ContactPoint, Location, DirectoryEntry, DirectoryAudit

CONTACT = ("contact.edit","contact.manage")
PLACES = ("places.edit","places.manage")
CAPS = CONTACT + PLACES


class ContactForm(forms.ModelForm):
    class Meta:
        model = ContactPoint
        fields = ("kind", "label", "value", "position")
        labels = dict(kind="Способ связи", label="Подпись", value="Официальный контакт", position="Порядок")
        help_texts = dict(value="Только организационная почта или телефон в международном формате с +.")


class LocationForm(forms.ModelForm):
    public_address = forms.CharField(label="Публичный адрес в Красноярске", max_length=300)

    class Meta:
        model = Location
        fields = ("name", "public_address", "catalog_visible")
        labels = dict(name="Название места", catalog_visible="Показывать в каталоге мест")


def sites():
    return tuple("https://" + host + "/" for host in settings.REGION_WEBSITE_HOSTS
                 if not ("." + host.lower().rstrip(".")).endswith(".kclc.ru"))


class RegionForm(forms.ModelForm):
    website = forms.CharField(label="Официальный сайт", required=False, max_length=200,
                              help_text="Только согласованный адрес вида https://example.invalid/")

    class Meta:
        model = RegionalChurch
        fields = ("city", "name", "email", "website", "public_address", "description")
        labels = dict(city="Город", name="Официальное название", email="Организационная почта",
                      public_address="Публичный адрес", description="Описание")
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def clean_website(self):
        value = self.cleaned_data["website"]
        if value and value not in sites():
            raise ValidationError("Адрес отсутствует в списке согласованных сайтов.")
        return value

    def clean(self):
        values = super().clean()
        if not values.get("email") and not values.get("website"):
            raise ValidationError("Укажите подтверждённую почту или официальный сайт.")
        return values


def due(kind, grace=False):
    days = settings.REGION_REVIEW_DAYS if kind == "region" else settings.LOCATION_REVIEW_DAYS
    return timezone.now() - timedelta(days=days + (settings.DIRECTORY_GRACE_DAYS if grace else 0))


FORMS = {"contact": ContactForm, "location": LocationForm, "region": RegionForm}


def projection(entry):
    return entry.contact or entry.location or entry.region


@transaction.atomic
def change(key, pk, kind, generation, action, data=None, *, confirmed=False):
    if kind not in FORMS or action not in ("save", "publish", "hide", "withdraw"):
        raise ValidationError("Неизвестное действие.")
    edit, publish = CONTACT if kind=="contact" else PLACES
    session, _ = editor(key, [edit if action=="save" else publish], write=True)
    entry = DirectoryEntry.objects.select_for_update().filter(pk=pk).first()
    if entry is None:
        if action != "save" or generation != 0:
            raise ValidationError("Запись не найдена.")
        entry = DirectoryEntry(pk=pk)
    elif not getattr(entry, kind + "_id") or generation != entry.generation:
        raise ValidationError("Запись изменилась. Откройте её заново.")
    item = projection(entry)
    if item and item.withdrawn_at:
        raise ValidationError("Разрешение отозвано. Возобновление недоступно.")
    if action != "save" and not confirmed:
        raise ValidationError("Подтвердите действие.")
    if action in ("save", "publish"):
        form = FORMS[kind](data if action == "save" else entry.draft)
        if not form.is_valid():
            raise ValidationError("Сохраните проверенный черновик.")
        if item is None:
            item = form.save()
            setattr(entry, kind, item)
        if action == "save":
            entry.draft = form.cleaned_data
        else:
            for field, value in form.cleaned_data.items():
                setattr(item, field, value)
            item.approved = True
            item.verified_at = timezone.now()
            item.full_clean()
            item.save()
            entry.draft = {}
    else:
        item.approved = False
        if action == "withdraw":
            entry.draft = {}
            item.withdrawn_at = timezone.now()
            if kind == "contact":
                item.label, item.value = "", ""
            elif kind == "region":
                item.city = item.name = item.public_address = item.description = item.email = item.website = ""
            else:
                item.name, item.public_address, item.catalog_visible = "", "", False
        item.save()
    entry.generation += 1
    try:
        entry.save(force_insert=entry.generation == 1)
    except IntegrityError:
        raise ValidationError("Запись уже существует. Обновите список.")
    DirectoryAudit.objects.create(entry=entry, generation=entry.generation, action=action,
                                  actor=session.staff.account.public_id)
    return entry


def public_directory(request):
    if request.resolver_match is None:
        return {}
    if request.path.startswith(("/staff/", "/manage/", "/accounts/")) and not request.path.startswith("/staff/pages/visit/"):
        return {}
    return {"contacts": ContactPoint.objects.filter(approved=True, withdrawn_at=None,
        verified_at__isnull=False, direct_groups__isnull=True).order_by("position", "pk")[:12]}
