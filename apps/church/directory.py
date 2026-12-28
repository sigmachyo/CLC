from django import forms
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.editorial import editor
from .models import ContactPoint, Location, DirectoryEntry, DirectoryAudit

CAPS = ("content.edit", "content.publish")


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


FORMS = {"contact": ContactForm, "location": LocationForm}


def projection(entry):
    return entry.contact if entry.contact_id else entry.location


@transaction.atomic
def change(key, pk, kind, generation, action, data=None, *, confirmed=False):
    if kind not in FORMS or action not in ("save", "publish", "hide", "withdraw"):
        raise ValidationError("Неизвестное действие.")
    session, _ = editor(key, ["content.edit" if action == "save" else "content.publish"], write=True)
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
    if request.path.startswith(("/staff/", "/accounts/")) and not request.path.startswith("/staff/pages/visit/"):
        return {}
    return {"contacts": ContactPoint.objects.filter(approved=True, withdrawn_at=None,
        verified_at__isnull=False).order_by("position", "pk")[:12]}
