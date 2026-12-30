"""Preserve the previous bookmark while observing publication and withdrawal."""
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_safe

from .services import active_announcements


@require_safe
def conference(request):
    notice = get_object_or_404(active_announcements(), slug="mens-conference-2027")
    return redirect("announcement_detail", slug=notice.slug)
