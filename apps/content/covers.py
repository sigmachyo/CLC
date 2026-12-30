"""Private, immutable JPEG derivatives of owned editorial images."""
import os
from contextlib import contextmanager
from tempfile import NamedTemporaryFile
from hashlib import sha256
from io import BytesIO

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST, require_safe
from PIL import Image, ImageOps

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from .models import Announcement, EditorialImage, CoverAudit
from .notices import record
from .services import active_announcements
from .storage import reserve
from apps.events.models import Event


class Upload(forms.Form):
    image = forms.FileField(label="JPEG, PNG или WebP до 10 МБ")
    alt = forms.CharField(label="Описание изображения для экранного диктора", max_length=180)
    rights_ref = forms.RegexField(r"^[A-Za-z0-9_-]+$", label="Номер документа о правах без персональных данных", max_length=80)
    rights_until = forms.DateTimeField(required=False, label="Закрыть показ с этой даты и времени (Красноярск)",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"))
    perpetual = forms.BooleanField(required=False, label="Права бессрочные")
    own = forms.BooleanField(label="Это наша работа. Согласия получены, публикация разрешена без указания авторства.")

    def clean(self):
        data = super().clean()
        if "rights_until" not in data:
            return data
        until = data["rights_until"]
        if bool(until) == bool(data.get("perpetual")):
            raise ValidationError("Укажите срок или подтвердите бессрочные права.")
        if until and until <= timezone.now():
            self.add_error("rights_until", "Укажите время в будущем.")
        return data


def process(upload):
    if not 0 < upload.size <= 10_000_000:
        raise ValidationError("Размер файла должен быть от 1 байта до 10 МБ.")
    try:
        with Image.open(upload, formats=["PNG", "WEBP", "JPEG"]) as source:
            if source.width * source.height > 20_000_000 or getattr(source, "is_animated", False):
                raise ValidationError("Допустим один кадр до 20 мегапикселей.")
            if Image.MIME[source.format] != upload.content_type:
                raise ValidationError("Тип файла не соответствует содержимому.")
            source.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            rgba = ImageOps.exif_transpose(source).convert("RGBA")
            clean = Image.new("RGB", rgba.size, "white")
            clean.paste(rgba, mask=rgba.getchannel("A"))
            out = BytesIO()
            clean.save(out, "JPEG", quality=83)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, KeyError) as exc:
        raise ValidationError("Не удалось прочитать изображение.") from exc
    if out.tell() > 1_500_000:
        raise ValidationError("После обработки файл превышает 1,5 МБ. Уменьшите изображение.")
    return clean.size, out.getvalue()


def path(image):
    return settings.EDITORIAL_STORAGE / (image.file_key.hex + ".jpg")


def readable(image):
    if image and image.available:
        try:
            with path(image).open("rb") as stream:
                data = stream.read(image.size + 1)
        except OSError:
            return None
        if len(data) == image.size and sha256(data).hexdigest() == image.digest:
            return data


def scope(key, slug, event, actions, *, write=False):
    if event:
        owner = Event.objects.filter(slug=slug).first()
        if not owner:
            raise Http404
        caps = ["event.manage" if a == "edit" else "event." + a for a in actions]
        session, _ = editor(key, caps, event_id=owner.pk, write=write)
    else:
        session, _ = editor(key, ["content." + a for a in actions], write=write)
        owner = Announcement.objects.filter(slug=slug).first()
        if not owner:
            raise Http404
    return session, owner


def change(key, slug, generation, action, *, upload=None, target=None, event=False):
    if action not in ("add", "remove", "withdraw"):
        raise Http404
    caps = ["publish" if action == "withdraw" else "edit"]
    scope(key, slug, event, caps)
    with staged(action, upload) as image:
        with transaction.atomic():
            session, owner = scope(key, slug, event, caps, write=True)
            actor = session.staff.account.public_id
            item = type(owner).objects.select_for_update().filter(pk=owner.pk, generation=generation).first()
            if not item:
                raise ValidationError("Версия изменилась. Обновите редактор.")
            if action == "withdraw":
                version = item.versions.filter(cover__public_id=target).order_by("-number").first()
                if not version or not EditorialImage.objects.filter(pk=version.cover_id, withdrawn_at=None).update(
                        withdrawn_at=timezone.now(), withdrawn_by=actor):
                    raise ValidationError("Обложка уже недоступна.")
            else:
                version = item.versions.filter(phase="draft").first()
                if not event and version and version.occurrence_id:
                    raise ValidationError("Обложка загружается в редакторе мероприятия.")
                if not version or (action == "remove" and not version.cover_id):
                    raise ValidationError("Сохраните черновик.")
                previous = version.cover.public_id if version.cover_id else None
                version.cover = None
                if action == "add":
                    if not image.available:
                        raise ValidationError("Срок прав истёк во время обработки.")
                    image.creator = actor
                    image.save(force_insert=True)
                    version.cover = image
                version.author = actor
                version.save(update_fields=["author", "cover"])
            if event:
                from apps.events.editorial import record as log_event
                log_event(item, actor, "cover." + action, version.number)
            else:
                record(item, actor, "cover." + action, version.number)
            CoverAudit.objects.create(actor=actor, generation=item.generation, action=action,
                image=target if action=="withdraw" else image.public_id if image else previous,
                replaced=previous if image else None, **({"event":item} if event else {"announcement":item}))


@contextmanager
def staged(action, upload):
    if action != "add":
        yield None
        return
    with reserve():
        with _stage_upload(upload) as image:
            yield image


@contextmanager
def _stage_upload(upload):
    if not upload.is_valid():
        raise ValidationError("Проверьте поля обложки.")
    with stage_image(upload.cleaned_data) as image:
        yield image


@contextmanager
def stage_image(fields):
    (width, height), data = process(fields["image"])
    created = None
    try:
        image = EditorialImage(width=width, height=height, size=len(data),
            digest=sha256(data).hexdigest(), alt=fields["alt"], rights_ref=fields["rights_ref"],
            rights_until=fields["rights_until"])
        file = path(image)
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=file.parent, prefix=".stage-") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(stream.name, file)
            created = file
        if not readable(image):
            raise OSError("storage verification")
        yield image
    except Exception:
        if created:
            created.unlink(missing_ok=True)
        raise


def serve(image):
    data = readable(image)
    if not data:
        raise Http404
    response = HttpResponse(data, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_safe
def public(request, slug, uid, event=False):
    if event:
        item = Event.objects.select_related("cover").filter(slug=slug, status="published", cover__public_id=uid).first()
        if not item:
            raise Http404
        return serve(item.cover)
    item = active_announcements().filter(slug=slug, kind="information", cover__public_id=uid).first()
    if not item:
        raise Http404
    return serve(item.cover)


@protected
@require_safe
def preview(request, slug, number, event=False):
    _, owner = scope(session_id(request), slug, event, ["view","edit","publish"])
    version = owner.versions.select_related("cover").filter(number=number).first()
    if not version:
        raise Http404
    return serve(version.cover)


class Decision(forms.Form):
    action = forms.ChoiceField(choices=[(a,a) for a in ("add","remove","withdraw")])
    generation = forms.IntegerField(min_value=1, max_value=2**63-1)
    target = forms.UUIDField(required=False)
    confirm = forms.BooleanField(required=False)


@protected
@require_POST
def update(request, slug, event=False):
    key = session_id(request)
    scope(key, slug, event, ["edit","publish"])
    decision = Decision(request.POST)
    upload = Upload(request.POST, request.FILES)
    if not decision.is_valid():
        raise Http404
    fields = decision.cleaned_data
    if fields["action"] == "withdraw" and not (fields["confirm"] and fields["target"]):
        raise Http404
    try:
        change(key, slug, fields["generation"], fields["action"], upload=upload, target=fields["target"], event=event)
    except (ValidationError, OSError) as exc:
        return render(request, "cms/cover_error.html", {"slug": slug, "event": event,
            "errors": exc.messages if isinstance(exc, ValidationError) else ["Хранилище недоступно."],
            "form": upload if fields["action"] == "add" else None}, status=400)
    return redirect("cms_event" if event else "cms_notice", slug=slug)
