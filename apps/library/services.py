"""Approved watch links and provider player URLs."""
import re
from urllib.parse import urlsplit, parse_qs, urlencode

from django import forms
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.accounts.editorial import editor
from .models import Material, Source, LibraryAudit

CAPS = ("media.library","media.manage","media.publish")
PATTERNS = {"rutube":r"[0-9a-f]{32}", "youtube":r"[a-zA-Z0-9_-]{11}",
            "podster":r"[a-zA-Z0-9_-]{1,80}/[a-zA-Z0-9_-]{1,90}",
            "vk":r"-?[0-9]{1,16}_[0-9]{1,16}"}
BASE = {"rutube":"https://rutube.ru/video/", "youtube":"https://www.youtube.com/watch?v=",
        "podster":"https://podster.fm/podcasts/", "vk":"https://vkvideo.ru/video"}


def identity(url):
    error = ValidationError("Нужна прямая HTTPS-ссылка на выпуск RUTUBE, YouTube, VK Видео или Podster.")
    try:
        parts = urlsplit(url)
        params = parse_qs(parts.query,keep_blank_values=True,max_num_fields=12)
    except ValueError:
        raise error
    if parts.scheme!="https" or parts.fragment or any(c.isspace() for c in url):
        raise error
    path = parts.path.rstrip("/")
    if parts.netloc=="rutube.ru" and path.startswith("/video/"):
        provider, code = "rutube",path[7:].lower()
    elif parts.netloc in ("youtube.com","www.youtube.com") and path=="/watch" and len(params.get("v",[]))==1:
        provider, code = "youtube",params["v"][0]
    elif parts.netloc=="youtu.be":
        provider, code = "youtube",path[1:]
    elif parts.netloc in ("vk.com", "vkvideo.ru") and path.startswith("/video"):
        provider, code = "vk", path[6:]
    elif parts.netloc=="kclcfamily.podster.fm" and re.fullmatch(r"/e/[0-9]{1,14}", path):
        provider, code = "podster", "kclcfamily/" + path[3:]
    elif parts.netloc=="podster.fm" and path.startswith("/podcasts/"):
        provider, code = "podster",path[10:]
    else:
        raise error
    if not re.fullmatch(PATTERNS[provider],code):
        raise error
    return provider,code


def link(source):
    if source.provider not in BASE or not re.fullmatch(PATTERNS[source.provider],source.external_id):
        return None
    if source.provider=="podster" and re.fullmatch(r"kclcfamily/[0-9]{1,14}", source.external_id):
        return "https://kclcfamily.podster.fm/e/" + source.external_id.split("/")[1]
    return BASE[source.provider]+source.external_id+("/" if source.provider=="rutube" else "")


def embed(source):
    if not link(source):
        return None
    code = source.external_id
    if source.provider == "rutube":
        return f"https://rutube.ru/play/embed/{code}/"
    if source.provider == "youtube":
        return f"https://www.youtube-nocookie.com/embed/{code}"
    if source.provider == "vk":
        owner, video = code.split("_")
        return "https://vkvideo.ru/video_ext.php?" + urlencode({"oid": owner, "id": video})
    if re.fullmatch(r"kclcfamily/[0-9]{1,14}", code):
        return "https://podster.fm/new/player/large?" + urlencode({
            "episode": code.split("/")[1], "podcast": "46787", "modalPage": "episode",
            "playerType": "episode", "showList": "false", "theme": "light",
        })
    return None


def playback(source):
    return {"name": source.get_provider_display(), "embed": embed(source), "url": link(source)}


def current():
    now = timezone.now()
    return Source.objects.filter(state="approved",checked_at__lte=now,expires_at__gt=now).filter(
        Q(channel=None) | Q(channel__enabled=True,channel__expires_at__gt=now))


def visible():
    return Material.objects.filter(status="published",published_at__lte=timezone.now()).filter(
        Exists(current().filter(material_id=OuterRef("pk")))).order_by("-published_at","pk")


class Metadata(forms.ModelForm):
    class Meta:
        model = Material
        fields = ("title","kind","summary","recorded","speaker","duration")
        labels = dict(title="Название",kind="Категория",summary="Краткое описание",recorded="Дата записи",
                      speaker="Разрешённое имя автора",duration="Длительность в секундах")
        widgets = {"summary":forms.Textarea(attrs={"rows":4}),
                   "recorded":forms.DateInput(format="%Y-%m-%d",attrs={"type":"date"})}

    def clean_recorded(self):
        day = self.cleaned_data["recorded"]
        if day and day>timezone.localdate():
            raise ValidationError("Дата записи не может быть в будущем.")
        return day


class Attachment(forms.Form):
    url = forms.CharField(label="Официальная ссылка",max_length=400)
    priority = forms.IntegerField(label="Приоритет (меньше — раньше)",min_value=1,max_value=100,initial=10)
    expires_at = forms.DateTimeField(label="Повторно проверить права до (Красноярск)",
                                    widget=forms.DateTimeInput(attrs={"type":"datetime-local"}))

    def clean_url(self):
        return identity(self.cleaned_data["url"])

    def clean_expires_at(self):
        expiry = self.cleaned_data["expires_at"]
        if expiry<=timezone.now():
            raise ValidationError("Срок проверки уже истёк.")
        return expiry


@transaction.atomic
def change(key,pk,version,action,data=None,*,confirmed=False,source_id=None):
    if action not in ("save","attach","approve","block","publish","hide","archive","revoke"):
        raise ValidationError("Неизвестное действие.")
    manage = action in ("save","attach")
    session, _ = editor(key,["media.manage" if manage else "media.publish"],write=True)
    item = Material.objects.select_for_update().filter(pk=pk).first()
    if (item and (item.generation!=version or item.status=="revoked")) or (
            not item and (version or action!="save")):
        raise ValidationError("Материал недоступен или версия изменилась.")
    if not manage and not confirmed:
        raise ValidationError("Подтвердите проверку прав и действие.")
    source = None
    now = timezone.now()
    if action in ("save","publish"):
        form = Metadata(data if action=="save" else item.draft)
        if not form.is_valid():
            raise ValidationError("Сохраните проверенный черновик.")
        if not item:
            item = form.save(commit=False)
            item.pk = pk
        if action=="save":
            item.draft = dict(form.cleaned_data)
            if item.draft["recorded"]:
                item.draft["recorded"] = item.draft["recorded"].isoformat()
        else:
            if not current().filter(material=item).exists():
                raise ValidationError("Нет проверенного источника.")
            for field,value in form.cleaned_data.items():
                setattr(item,field,value)
            item.status="published"
            item.published_at = item.published_at or now
            item.draft={}
    elif action=="attach":
        form = Attachment(data)
        if not form.is_valid():
            raise ValidationError("Проверьте ссылку и срок прав.")
        values = form.cleaned_data.copy()
        provider, code = values.pop("url")
        try:
            source = Source.objects.create(material=item,provider=provider,external_id=code,**values)
        except IntegrityError:
            raise ValidationError("Этот источник уже зарегистрирован. Проверьте существующий материал.")
    elif action in ("approve","block"):
        source = item.sources.select_for_update().filter(pk=source_id).first()
        if not source or source.state=="revoked":
            raise ValidationError("Источник недоступен.")
        if action=="approve":
            if source.expires_at<=now or not link(source):
                raise ValidationError("Источник не прошёл проверку.")
            source.state = "approved"
            source.checked_at = now
        else:
            source.state = "revoked"
        source.save()
    else:
        item.status = {"hide":"hidden","archive":"archived","revoke":"revoked"}[action]
        if action=="revoke":
            item.sources.update(state="revoked")
            item.draft={}
    item.generation+=1
    try:
        item.save(force_insert=item.generation==1)
    except IntegrityError:
        raise ValidationError("Обновите версию материала.")
    LibraryAudit.objects.create(material=item,source=source,generation=item.generation,action=action,
                                actor=session.staff.account.public_id)
    return item
