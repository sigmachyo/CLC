"""Calendar windows are local dates and half-open, even across a UTC day boundary."""
from calendar import Calendar
from datetime import datetime, time, timedelta
from itertools import chain
from urllib.parse import urlencode

from django import forms
from django.core.paginator import Paginator
from django.utils import timezone

from .models import EventCategory
from .recurrence import CHURCH_TZ
from .services import public_occurrences
from .resolver import virtual, order
from django.db.models import Q


def calendar_rows(now):
    return public_occurrences().filter(event__show_in_calendar=True, effective_end_at__gt=now,
        schedule_state__in=["scheduled", "cancelled"]).order_by("effective_start_at", "pk")


def month_grid(day, now, category=""):
    today = now.astimezone(CHURCH_TZ).date()
    first = day.replace(day=1)
    following = (first + timedelta(days=32)).replace(day=1)
    start = max(today, first)
    stop = datetime.combine(following, time.min, tzinfo=CHURCH_TZ)
    filters = {"event__show_in_calendar": True}
    if category:
        filters.update(event__category__enabled=True, event__category__code=category)
    rows = calendar_rows(now).filter(**filters, schedule_state="scheduled", effective_start_at__lt=stop,
        effective_end_at__gt=datetime.combine(start, time.min, tzinfo=CHURCH_TZ))
    intervals = rows.values_list("effective_start_at", "effective_end_at", "event__title").iterator()
    computed = virtual(start - timedelta(days=7), following, filters=filters)
    by_day = {}
    for begin, end, title in chain(intervals, (
        (row.effective_start_at, row.effective_end_at, row.event.title) for row in computed
    )):
        if end <= now:
            continue
        cursor = max(start, begin.astimezone(CHURCH_TZ).date())
        last = min(following - timedelta(days=1), (end - timedelta(microseconds=1)).astimezone(CHURCH_TZ).date())
        while cursor <= last:
            entry = by_day.setdefault(cursor, {"title": title, "count": 0})
            entry["count"] += 1
            cursor += timedelta(days=1)
    return {
        "first": first, "today": today, "selected": day, "category": category,
        "previous": max(today, (first - timedelta(days=1)).replace(day=1)) if first > today else None,
        "following": following if following.year <= 9998 else None,
        "cells": [(d, by_day.get(d)) for d in Calendar().itermonthdates(day.year, day.month)],
    }


class CalendarForm(forms.Form):
    day = forms.DateField(label="Начиная с даты", input_formats=["%Y-%m-%d"],
                          widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    span = forms.TypedChoiceField(label="Период", coerce=int, choices=[(1, "Один день"), (7, "7 дней"), (30, "30 дней")])
    category = forms.ChoiceField(label="Категория", required=False)

    def __init__(self, params, today, categories):
        super().__init__({"day": params.get("day", today.isoformat()), "span": params.get("span", 30),
                          "category": params.get("category", "")})
        self.today = today
        self.fields["day"].widget.attrs["min"] = today.isoformat()
        self.fields["category"].choices = [("", "Все категории"), *categories]

    def clean_day(self):
        day = self.cleaned_data["day"]
        if day < self.today or day.year > 9998:
            raise forms.ValidationError("Выберите сегодняшний день или будущую дату до 9999 года.")
        return day


def calendar_context(params, now=None):
    now = now or timezone.now()
    today = now.astimezone(CHURCH_TZ).date()
    rows = calendar_rows(now)
    categories = list(EventCategory.objects.filter(
        Q(pk__in=rows.order_by().values("event__category_id")) |
        Q(event__kind="recurring", event__show_in_calendar=True, event__status="published",
          event__recurrence_rules__isnull=False) & (Q(event__recurrence_rules__effective_to__isnull=True) |
          Q(event__recurrence_rules__effective_to__gt=today)),
        enabled=True).distinct().values_list("code", "label"))
    form = CalendarForm(params, today, categories)
    context = {"form": form, "categories": categories}
    if not form.is_valid():
        return context
    data = form.cleaned_data
    day, span, category = data["day"], data["span"], data["category"]
    if category:
        rows = rows.filter(event__category__enabled=True, event__category__code=category)
    start = datetime.combine(day, time.min, tzinfo=CHURCH_TZ)
    stop = start + timedelta(days=span)
    window = rows.filter(effective_start_at__lt=stop, effective_end_at__gt=start)
    filters = {"event__show_in_calendar": True}
    if category:
        filters.update(event__category__enabled=True, event__category__code=category)
    computed = [r for r in virtual(day-timedelta(days=7), stop.date(), filters=filters)
                if r.effective_end_at > max(start, now)]
    if computed:
        window = sorted([*window, *computed], key=order)
    page = Paginator(window, 20).get_page(params.get("page"))
    query = {"span": span, "category": category}
    context["mode_query"] = urlencode(dict(query, day=day, page=page.number))
    list_view = params.get("view") == "list"
    if list_view:
        query["view"] = "list"
    else:
        context["month"] = month_grid(day, now, category)
    context.update(page_obj=page, start=day, end=stop.date() - timedelta(days=1),
                   current=urlencode(dict(query, day=day)),
                   following=urlencode(dict(query, day=stop.date())) if stop.year < 9999 else None,
                   previous=urlencode(dict(query, day=max(today, day-timedelta(days=span)))) if day > today else None)
    context["selected_category"] = dict(categories).get(category)
    context["periods"] = [
        (label, urlencode(dict(query, day=today + timedelta(days=offset), span=length)),
         day == today + timedelta(days=offset) and span == length)
        for label, offset, length in [
            ("Сегодня", 0, 1), ("Завтра", 1, 1), ("7 дней", 0, 7), ("30 дней", 0, 30)
        ]
    ]
    if list_view or day != today or span != 30 or category or page.number != 1:
        origin = dict(cal_day=day, cal_span=span, cal_category=category, cal_page=page.number)
        if list_view:
            origin["cal_view"] = "list"
        context["calendar_origin"] = urlencode(origin)
    if not page.paginator.count:
        first = rows.filter(effective_start_at__gte=stop, schedule_state="scheduled").first()
        if stop.year < 9998:
            computed = virtual(stop.date(), stop.date()+timedelta(days=460), filters=filters, first_only=True)
            first = min(([first] if first else []) + computed, key=order, default=None)
        if first:
            date = first.effective_start_at.astimezone(CHURCH_TZ).date()
            context.update(nearest=date, jump=urlencode(dict(query, day=date)))
    return context


def calendar_return(params):
    """Rebuild only a local calendar query. Never accept a destination URL."""
    from datetime import date
    from django.core.validators import validate_slug
    from django.core.exceptions import ValidationError

    try:
        day = date.fromisoformat(params["cal_day"])
        span = params["cal_span"]
        page = params["cal_page"]
        category = params.get("cal_category", "")
        if category:
            validate_slug(category)
    except (KeyError, ValueError, ValidationError):
        return ""
    if (day < timezone.localdate(timezone=CHURCH_TZ) or day.year > 9998
            or span not in ("1", "7", "30") or len(category) > 60
            or not page.isascii() or not page.isdigit() or len(page) > 9 or int(page) < 1):
        return ""
    query = dict(day=day, span=span, category=category, page=page)
    if params.get("cal_view") == "list":
        query["view"] = "list"
    return urlencode(query)
