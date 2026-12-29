"""Private, immutable JPEG derivatives of owned editorial images."""
import os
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
from .models import Announcement, AnnouncementRevision, EditorialImage
from .notices import record
from .services import active_announcements
from .storage import reserve


class Upload(forms.Form):
    image = forms.FileField(label="JPEG, PNG или WebP до 10 МБ")
    alt = forms.CharField(label="Описание изображения для экранного диктора", max_length=180)
    rights_ref = forms.RegexField(r"^[A-Za-z0-9_-]+$", label="Номер документа о правах без персональных данных", max_length=80)
    own = forms.BooleanField(label="Это наша работа. Согласия получены, публикация разрешена бессрочно без указания авторства.")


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


def change(key, slug, generation, action, *, upload=None, target=None):
    if action not in ("add", "remove", "withdraw"):
        raise Http404
    caps = ["content.publish" if action == "withdraw" else "content.edit"]
    editor(key, caps)
    if action == "add":
        with reserve():
            return _change(key, slug, generation, action, caps, upload, target)
    return _change(key, slug, generation, action, caps, upload, target)


def _change(key, slug, generation, action, caps, upload, target):
    if action == "add":
        if not upload.is_valid():
            raise ValidationError("Проверьте поля обложки.")
        fields = upload.cleaned_data
        (width, height), data = process(fields["image"])
    created = None
    try:
        if action == "add":
            image = EditorialImage(width=width, height=height, size=len(data),
                digest=sha256(data).hexdigest(), alt=fields["alt"], rights_ref=fields["rights_ref"])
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
        with transaction.atomic():
            session, _ = editor(key, caps, write=True)
            actor = session.staff.account.public_id
            item = Announcement.objects.select_for_update().filter(slug=slug, generation=generation).first()
            if not item:
                raise ValidationError("Версия изменилась. Обновите редактор.")
            if action == "withdraw":
                version = item.versions.filter(cover__public_id=target).order_by("-number").first()
                if not version or not EditorialImage.objects.filter(pk=version.cover_id, withdrawn_at=None).update(
                        withdrawn_at=timezone.now(), withdrawn_by=actor):
                    raise ValidationError("Обложка уже недоступна.")
            else:
                version = item.versions.filter(phase="draft", occurrence=None).first()
                if not version or (action == "remove" and not version.cover_id):
                    raise ValidationError("Сохраните информационный черновик.")
                version.cover = None
                if action == "add":
                    image.creator = actor
                    image.save(force_insert=True)
                    version.cover = image
                version.author = actor
                version.save(update_fields=["author", "cover"])
            record(item, actor, "cover." + action, version.number)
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
def public(request, slug, uid):
    item = active_announcements().filter(slug=slug, kind="information", cover__public_id=uid).first()
    if not item:
        raise Http404
    return serve(item.cover)


@protected
@require_safe
def preview(request, slug, number):
    editor(session_id(request), ["content.edit", "content.publish"])
    version = AnnouncementRevision.objects.select_related("cover").filter(
        announcement__slug=slug, number=number).first()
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
def update(request, slug):
    key = session_id(request)
    editor(key, ["content.edit","content.publish"])
    decision = Decision(request.POST)
    upload = Upload(request.POST, request.FILES)
    if not decision.is_valid():
        raise Http404
    fields = decision.cleaned_data
    if fields["action"] == "withdraw" and not (fields["confirm"] and fields["target"]):
        raise Http404
    try:
        change(key, slug, fields["generation"], fields["action"], upload=upload, target=fields["target"])
    except (ValidationError, OSError) as exc:
        return render(request, "cms/cover_error.html", {"slug": slug,
            "errors": exc.messages if isinstance(exc, ValidationError) else ["Хранилище недоступно."],
            "form": upload if fields["action"] == "add" else None}, status=400)
    return redirect("cms_notice", slug=slug)
