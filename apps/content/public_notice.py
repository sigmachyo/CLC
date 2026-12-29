"""Date-only public announcement. No guessed occurrence or registration."""
from datetime import date

from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe


def conference_date():
    day = date(2027, 2, 27)
    return day if timezone.localdate() <= day else None


@require_safe
def conference(request):
    day = conference_date()
    if not day:
        raise Http404
    return render(request, "conference.html", {"conference_date": day})
