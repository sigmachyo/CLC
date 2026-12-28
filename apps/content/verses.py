"""One checked local quotation per church date. Public reads never assign or render."""
from datetime import timedelta

from django import forms
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Max, Q
from django.utils import timezone

from apps.accounts.editorial import editor
from .models import Verse, VerseAudit, VerseDay

CAPS = ("content.edit","content.publish")
DAYS = 7


def lock_calendar():
    if connection.vendor=="postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(740901)")


def allowed(day):
    return Verse.objects.filter(state="approved", valid_from__lte=day).filter(
        Q(valid_until=None) | Q(valid_until__gte=max(day, timezone.localdate())))


def published(day):
    today = timezone.localdate()
    if day>today:
        return None
    return VerseDay.objects.select_related("verse").filter(day=day,
        verse__valid_from__lte=day).filter(Q(verse__state="approved") | Q(verse__state="disabled",verse__disabled_on__gte=day)).filter(Q(verse__valid_until=None) | Q(verse__valid_until__gte=today)).first()


class Citation(forms.ModelForm):
    class Meta:
        model = Verse
        fields = ("text","reference","passage","translation","attribution","source","valid_from","valid_until")
        labels = dict(text="Точный текст",reference="Библейская ссылка",passage="Код группы отрывков",
            translation="Перевод",attribution="Обязательная подпись",source="Издание и основание разрешения",
            valid_from="Действует с",valid_until="По дату включительно")
        widgets = {"text": forms.Textarea(attrs={"rows":5}),
                   "valid_from":forms.DateInput(format="%Y-%m-%d",attrs={"type":"date"}),
                   "valid_until":forms.DateInput(format="%Y-%m-%d",attrs={"type":"date"})}

    def clean_passage(self):
        return self.cleaned_data["passage"].lower()


@transaction.atomic
def create(key,data):
    session, _ = editor(key,["content.edit"],write=True)
    form = Citation(data)
    if not form.is_valid():
        raise ValidationError("Проверьте текст и источник.")
    verse = form.save()
    VerseAudit.objects.create(verse=verse,version=verse.version,actor=session.staff.account.public_id,action="save")
    return verse


@transaction.atomic
def decide(key,pk,version,action,confirmed):
    session, _ = editor(key,["content.publish"],write=True)
    lock_calendar()
    verse = Verse.objects.select_for_update().filter(pk=pk).first()
    transitions = {"approve":("draft","approved"),"disable":("approved","disabled"),
                   "revoke":("draft approved disabled","revoked")}
    if not confirmed or not verse or verse.version!=version or action not in transitions or (
            verse.state not in transitions[action][0].split()):
        raise ValidationError("Проверьте состояние версии и подтвердите действие.")
    verse.state = transitions[action][1]
    if action=="approve":
        if verse.valid_until and verse.valid_until < timezone.localdate():
            raise ValidationError("Срок разрешения истёк.")
        verse.approved_at = timezone.now()
    if action=="disable":
        verse.disabled_on = timezone.localdate()
    verse.version += 1
    verse.full_clean()
    verse.save()
    VerseAudit.objects.create(verse=verse,version=verse.version,actor=session.staff.account.public_id,action=action)
    return verse


def _assign(day, current, verse, origin, actor=None):
    assignment = current or VerseDay(day=day)
    if current:
        assignment.revision += 1
    assignment.verse = verse
    assignment.origin = origin
    assignment.image = ""
    assignment.size = 0
    assignment.save()
    VerseAudit.objects.create(verse=verse,day=day,version=assignment.revision,action=origin,actor=actor)
    return assignment


@transaction.atomic
def manual(key,day,pk,revision,confirmed):
    session, _ = editor(key,["content.publish"],write=True)
    lock_calendar()
    today = timezone.localdate()
    if not confirmed or not today<=day<=today+timedelta(days=DAYS):
        raise ValidationError("Подтвердите дату в пределах ближайшей недели.")
    verse = allowed(day).filter(pk=pk).first()
    current = VerseDay.objects.filter(day=day).first()
    if not verse or (current.revision if current else 0)!=revision:
        raise ValidationError("Назначение или разрешение изменилось.")
    return _assign(day,current,verse,"manual",session.staff.account.public_id)


@transaction.atomic
def plan():
    lock_calendar()
    today = timezone.localdate()
    last = dict(VerseDay.objects.filter(day__lt=today).values("verse__passage").annotate(
        latest=Max("day")).values_list("verse__passage","latest"))
    planned = {x.day:x for x in VerseDay.objects.select_related("verse").filter(
        day__range=(today,today+timedelta(days=DAYS)))}
    count = 0
    for offset in range(DAYS+1):
        day = today+timedelta(days=offset)
        current = planned.get(day)
        pool = list(allowed(day).order_by("pk"))
        if current and (any(v.pk==current.verse_id for v in pool) or (day==today and published(day))):
            last[current.verse.passage] = day
            continue
        if not pool:
            continue
        reserved = {x.verse.passage for d,x in planned.items() if d>day and x.verse.state=="approved"}
        verse = min(pool,key=lambda v:(last.get(v.passage)==day-timedelta(days=1),
            v.passage in reserved, v.passage in last, last.get(v.passage), v.pk))
        _assign(day,current,verse,"reserve" if current else "auto")
        last[verse.passage] = day
        count += 1
    return count
