"""Bounded public search, no query history, no user or staff models."""
from threading import BoundedSemaphore
from time import time

from django import forms
from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction, OperationalError
from django.db.models import Case, CharField, F, Func, Q, Value, When, OuterRef, Subquery
from django.db.models.functions import Concat, Lower
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from apps.church.directory import due, sites
from apps.church.groups import visible as groups
from apps.church.ministries import visible as ministries
from apps.church.models import Location, RegionalChurch
from apps.content.models import Page
from apps.content.services import active_announcements
from apps.events.models import Event
from apps.library.services import visible as materials
from apps.events.services import upcoming
from apps.events.resolver import upcoming_virtual, order

SECTIONS = [("", "Все"), ("events", "Мероприятия и объявления"), ("ministries", "Служения"),
            ("library", "Медиатека"), ("groups", "Домашние группы"), ("info", "Информация и места")]
SIZE = 15
DEPTH = 5
SLOTS = BoundedSemaphore(4)


def normalized(text):
    return " ".join(text.lower().replace("ё","е").split())


class SearchForm(forms.Form):
    q = forms.CharField(label="Что найти?", max_length=100, widget=forms.TextInput(
        attrs={"placeholder":"Название или тема", "type":"search","autocomplete":"off"}))
    section = forms.ChoiceField(label="Раздел", choices=SECTIONS, required=False)
    page = forms.IntegerField(min_value=1, max_value=DEPTH, required=False, widget=forms.HiddenInput)

    def clean_q(self):
        value = normalized(self.cleaned_data["q"])
        if len(value)<2 or len(value.split())>8 or not any(c.isalnum() for c in value):
            raise forms.ValidationError("Введите от двух символов и не более восьми слов.")
        return value


def folded(expr):
    if connection.vendor=="sqlite":
        return Func(expr,function="kclc_fold",output_field=CharField())
    upper = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯё"
    return Lower(Func(expr, Value(upper), Value(upper.lower().replace("ё","е")),
                      function="translate",output_field=CharField()))


def matches(rows, query, title, *fields):
    parts = [F(title)]
    for field in fields:
        parts.extend([Value(" "), F(field)])
    rows = rows.alias(_title=folded(F(title)), _text=folded(Concat(*parts,output_field=CharField())))
    for word in query.split():
        rows = rows.filter(_text__contains=word)
    return rows.annotate(rank=Case(When(_title=query,then=0), When(_title__startswith=query,then=1),
        When(_title__contains=query,then=2), default=3)).order_by("rank","pk")[:SIZE*DEPTH+1]


def results(query,section):
    hits = {}
    now = timezone.now()

    def add(row, label, title, excerpt, route, *args, meeting=None, anchor=""):
        url = reverse(route,args=args) + anchor
        hits[url] = dict(url=url,label=label,title=title,excerpt=excerpt[:160],meeting=meeting,rank=row.rank)

    if section in ("","info"):
        for name, title in (("privacy_text", "Политика конфиденциальности"),
                            ("personal_text", "Политика в отношении обработки персональных данных"),
                            ("policies", "Правовая информация")):
            if query in normalized(title):
                hits[name] = dict(url=reverse(name), label="Документ", title=title,
                                  excerpt="", meeting=None, rank=0)
        if query in ("эфир","трансляция","прямой эфир","трансляции"):
            hits["live"] = dict(url=reverse("live"),label="Страница",title="Трансляции",excerpt="",meeting=None,rank=0)
        if query in ("стих","стих дня","стихи"):
            hits["verse"] = dict(url=reverse("verse"),label="Страница",title="Стих дня",excerpt="",meeting=None,rank=0)
        pages = Page.objects.filter(published_revision__page_id=F("pk"),
            published_revision__published_at__isnull=False).select_related("published_revision")
        for row in matches(pages,query,"published_revision__title","published_revision__body"):
            if row.code in Page.Code.values:
                add(row,"Страница",row.published_revision.title,row.published_revision.body,row.code)
        places = Location.objects.filter(approved=True,catalog_visible=True,verified_at__isnull=False,withdrawn_at=None)
        for row in matches(places,query,"name","public_address"):
            add(row,"Место",row.name,row.public_address,"places",anchor=f"?item={row.pk}")
        regions = RegionalChurch.objects.filter(approved=True,withdrawn_at=None,verified_at__gt=due("region",True)
            ).filter(~Q(email="")|Q(website__in=sites()))
        for row in matches(regions,query,"name","city","description","public_address"):
            add(row,"Другой город",row.name,row.city,"regions",anchor=f"?item={row.pk}")
    if section in ("","library"):
        for row in matches(materials(),query,"title","speaker","summary"):
            add(row,row.get_kind_display(),row.title,row.summary,"material",row.pk)
    if section in ("","ministries"):
        for row in matches(ministries(),query,"title","direction__title","summary"):
            add(row,"Служение",row.title,row.summary,"ministry",row.pk)
    if section in ("","groups"):
        for row in matches(groups(),query,"title","district__name","category__name","summary"):
            add(row,"Домашняя группа",row.title,row.district.name,"group",row.pk)
    if section in ("","events"):
        from apps.content.public_notice import conference_date
        if conference_date() and query in "мужская конференция":
            hits["conference"] = dict(url=reverse("conference"), label="Анонс", title="Мужская конференция",
                excerpt="27 февраля 2027 · Красноярск", meeting=None, rank=0)
        notices = active_announcements(now).filter(kind="information")
        for row in matches(notices,query,"title","summary"):
            add(row,"Объявление",row.title,row.summary,"announcement_detail",row.slug)
        active = upcoming(now)
        events = Event.objects.filter(status="published").filter(Q(kind="recurring")|Q(pk__in=active.values("event_id")))
        candidates = list(matches(events,query,"title","category__label","summary"))
        if candidates:
            ids = [row.pk for row in candidates]
            nearest = active.filter(event_id=OuterRef("event_id")).values("pk")[:1]
            stored = active.filter(event_id__in=ids,pk=Subquery(nearest))
            computed = upcoming_virtual(now,event_id__in=ids) if any(x.kind=="recurring" for x in candidates) else []
            first = {}
            for meeting in sorted([*stored,*computed],key=order):
                first.setdefault(meeting.event_id,meeting)
            for row in candidates:
                if row.pk in first:
                    add(row,"Мероприятие",row.title,row.summary,"event_detail",row.slug,meeting=first[row.pk])
    return sorted(hits.values(),key=lambda x:(x["rank"],x["label"],
        x["meeting"].effective_start_at if x["meeting"] else now,x["url"]))


def limited(request):
    window = int(time() // 60)
    for name, value, limit in (("browser",request.COOKIES.get(settings.CSRF_COOKIE_NAME,""),30),
                              ("network",request.META.get("REMOTE_ADDR",""),300)):
        digest = salted_hmac("search."+name, f"{window}.{value}").hexdigest()
        key = "search:"+digest
        if not cache.add(key,1,timeout=65):
            try:
                if cache.incr(key)>limit:
                    return True
            except ValueError:
                return True
    return False


@sensitive_post_parameters()
@require_http_methods(["GET","POST"])
def search(request):
    if request.method=="GET":
        return render(request,"search.html",{"form":SearchForm()})
    if limited(request):
        return render(request,"search.html",{"form":SearchForm(),"busy":True},status=429)
    form = SearchForm(request.POST)
    if not form.is_valid():
        return render(request,"search.html",{"form":form},status=400)
    if not SLOTS.acquire(blocking=False):
        return render(request,"search.html",{"form":form,"busy":True},status=503)
    try:
        with transaction.atomic():
            if connection.vendor=="postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '500ms'")
            elif connection.vendor=="sqlite":
                connection.connection.create_function("kclc_fold",1,lambda text: normalized(text or ""), deterministic=True)
            data = form.cleaned_data
            hits = results(data["q"],data["section"])
    except OperationalError:
        return render(request,"search.html",{"form":form,"busy":True},status=503)
    finally:
        SLOTS.release()
    page = data["page"] or 1
    end = page*SIZE
    return render(request,"search.html",dict(form=form,items=hits[end-SIZE:end],searched=True,
        previous=page-1 if page>1 else None, following=page+1 if len(hits)>end and page<DEPTH else None))
