"""Offline rehearsal of a verified channel batch. No URL fetch or provider credentials."""
import json
import re
from datetime import date

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction, IntegrityError
from django.utils import timezone

from apps.accounts.editorial import editor
from .models import Channel, ChannelAudit, Material, Source, LibraryAudit
from .services import PATTERNS, Metadata


class Configuration(forms.ModelForm):
    class Meta:
        model = Channel
        fields = ("provider","identifier","owner","kind","priority","expires_at")
        labels = dict(provider="Площадка",identifier="Идентификатор канала",owner="Организация",
                      kind="Категория",priority="Приоритет",expires_at="Разрешение до (Красноярск)")
        widgets = {"expires_at":forms.DateTimeInput(attrs={"type":"datetime-local"})}

    def clean_expires_at(self):
        value = self.cleaned_data["expires_at"]
        if value<=timezone.now():
            raise ValidationError("Срок разрешения истёк.")
        return value


class Batch(forms.Form):
    payload = forms.CharField(label="Тестовые метаданные JSON",max_length=32000,
        widget=forms.Textarea(attrs={"rows":8,"autocomplete":"off"}))


@transaction.atomic
def configure(key,data):
    session, _ = editor(key,["media.publish"],write=True)
    form = Configuration(data)
    if not form.is_valid():
        raise ValidationError("Проверьте параметры канала.")
    try:
        channel = form.save()
    except IntegrityError:
        raise ValidationError("Канал уже зарегистрирован.")
    ChannelAudit.objects.create(channel=channel,version=1,actor=session.staff.account.public_id,action="create")
    return channel


def inspect(channel, payload):
    if channel.expires_at<=timezone.now() or len(payload)>32000:
        raise ValidationError("Истекло разрешение или превышен размер пакета.")
    try:
        rows = json.loads(payload)
    except (ValueError,RecursionError):
        raise ValidationError("Проверьте формат JSON.")
    if not isinstance(rows,list) or not 1<=len(rows)<=30:
        raise ValidationError("Передайте список из 1–30 записей.")
    seen = set()
    report = []
    for row in rows:
        if not isinstance(row,dict) or set(row)!={"id","channel","title","date","public","rights"}:
            raise ValidationError("У записи должен быть точный набор полей из примера.")
        if not all(isinstance(row[k],str) for k in ("id","channel","title","date")) or (
                row["channel"]!=channel.identifier or not re.fullmatch(PATTERNS[channel.provider],row["id"])):
            raise ValidationError("Проверьте идентификатор записи и канала.")
        if channel.provider=="podster" and not row["id"].startswith(channel.identifier+"/"):
            raise ValidationError("Выпуск относится к другому каналу.")
        if not row["title"].strip() or len(row["title"])>180 or any(ord(c)<32 for c in row["title"]):
            raise ValidationError("Проверьте название.")
        try:
            recorded = date.fromisoformat(row["date"])
        except ValueError:
            raise ValidationError("Проверьте дату.")
        code = row["id"]
        reason = "new"
        if row["public"] is not True or row["rights"] is not True or recorded>timezone.localdate():
            reason = "excluded"
        elif code in seen:
            reason = "duplicate"
        else:
            seen.add(code)
        report.append(dict(code=code,reason=reason,title=row["title"].strip(),recorded=recorded.isoformat()))
    existing = set(Source.objects.filter(provider=channel.provider,external_id__in=seen).values_list("external_id",flat=True))
    for row in report:
        if row["reason"]=="new" and row["code"] in existing:
            row["reason"]="duplicate"
    return report


def preview(key,channel,payload):
    editor(key,["media.publish"])
    report = inspect(channel,payload)
    if not channel.enabled and not any(r["reason"]=="new" for r in report):
        raise ValidationError("Для первой проверки нужна хотя бы одна допустимая новая запись.")
    token = signing.dumps([channel.pk,channel.version,payload,report],salt=f"library.batch.{key}",compress=True)
    return report,token


@transaction.atomic
def commit(key,pk,version,action,confirmed,token=""):
    session, _ = editor(key,["media.publish"],write=True)
    actor = session.staff.account.public_id
    channel = Channel.objects.select_for_update().filter(pk=pk).first()
    if not channel or not confirmed or channel.version!=version:
        raise ValidationError("Обновите канал и подтвердите действие.")
    count = skipped = 0
    if action=="stop" and channel.enabled:
        channel.source_set.update(state="revoked")
        channel.enabled = False
    elif action=="import":
        try:
            identity,expected,payload,report = signing.loads(token,salt=f"library.batch.{key}",max_age=300)
        except signing.BadSignature:
            raise ValidationError("Выполните повторный пробный импорт.")
        if identity!=pk or expected!=version or inspect(channel,payload)!=report:
            raise ValidationError("Пакет или связи изменились. Повторите проверку.")
        if not channel.enabled:
            action="approve"
        channel.enabled = True
        now = timezone.now()
        for row in report:
            if row["reason"]!="new":
                skipped += 1
                continue
            form = Metadata(dict(title=row["title"],kind=channel.kind,recorded=row["recorded"]))
            if not form.is_valid():
                raise ValidationError("Невозможно создать карточку.")
            item = form.save(commit=False)
            item.status="published"
            item.published_at=now
            item.generation=3
            item.save()
            try:
                source = Source.objects.create(material=item,channel=channel,provider=channel.provider,
                    external_id=row["code"],priority=channel.priority,checked_at=now,
                    expires_at=channel.expires_at,state="approved")
            except IntegrityError:
                raise ValidationError("Параллельное изменение источника. Повторите проверку.")
            for generation,step in enumerate(("attach","approve","publish"),1):
                LibraryAudit.objects.create(material=item,generation=generation,actor=actor,action=step,
                                            source=None if step=="publish" else source)
            count += 1
    else:
        raise ValidationError("Недопустимое действие.")
    channel.version += 1
    channel.save()
    ChannelAudit.objects.create(channel=channel,version=channel.version,actor=actor,action=action,
                                imported=count,skipped=skipped)
    return count
