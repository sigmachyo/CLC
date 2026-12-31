from django import forms
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from .models import PrayerRequest


class PrayerForm(forms.Form):
    body = forms.CharField(label="О чём помолиться?", max_length=800,
                           widget=forms.Textarea(attrs={"rows": 4}))
    public_consent = forms.BooleanField(required=False,
        label="Разрешаю опубликовать этот текст на молитвенной стене без моего имени")


@protected
@sensitive_post_parameters("body")
@require_http_methods(["GET", "POST"])
def wall(request):
    form = PrayerForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect("account_login")
        if form.is_valid():
            PrayerRequest.objects.create(author=request.user, **form.cleaned_data)
            return redirect("prayer_wall")
    public = PrayerRequest.objects.filter(public_consent=True, approved_at__isnull=False).values("body", "approved_at")
    own = PrayerRequest.objects.filter(author=request.user) if request.user.is_authenticated else PrayerRequest.objects.none()
    return render(request, "prayer.html", {"form": form,
        "wall": Paginator(public, 12).get_page(request.GET.get("page")),
        "own": Paginator(own, 8).get_page(request.GET.get("mine"))})


@protected
@require_POST
def withdraw(request, pk):
    if not request.user.is_authenticated:
        raise Http404
    PrayerRequest.objects.filter(pk=pk, author=request.user).delete()
    return redirect("prayer_wall")


@protected
@require_http_methods(["GET", "POST"])
def moderation(request):
    with transaction.atomic():
        session, _ = editor(session_id(request), ["prayer.moderate"], write=request.method == "POST")
        if request.method == "POST":
            pk = forms.IntegerField(min_value=1, max_value=2**63-1)
            try:
                target = pk.clean(request.POST.get("request"))
            except forms.ValidationError:
                raise Http404
            row = get_object_or_404(PrayerRequest.objects.select_for_update(), pk=target, public_consent=True)
            action = request.POST.get("action")
            if action not in ("approve", "hide"):
                raise Http404
            row.approved_at = timezone.now() if action == "approve" else None
            row.reviewed_by = session.staff.account.public_id
            row.save(update_fields=["approved_at", "reviewed_by"])
            return redirect("prayer_moderation")
    rows = Paginator(PrayerRequest.objects.all(), 20).get_page(request.GET.get("page"))
    return render(request, "prayer_moderation.html", {"rows": rows})
