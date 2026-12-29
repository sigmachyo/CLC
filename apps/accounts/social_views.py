"""Loopback-only test harness. These routes never redirect to an external site."""
from django.core.exceptions import PermissionDenied
from django.contrib.auth import logout
from django.http import Http404
from django.shortcuts import render, redirect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from . import social
from .models import SocialIdentity
from .views import _login, _forget_flow, sandbox


def local(request):
    if (not request.is_secure() or not social.enabled()
            or request.META.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"}):
        raise Http404
    if not request.session.session_key:
        request.session.create()
    request.session["local_identity_flow"] = True
    return request.session.session_key, request.user if request.user.is_authenticated else None


@sandbox
@sensitive_post_parameters()
@require_POST
def start(request, provider):
    browser, owner = local(request)
    action = request.POST.get("action")
    if len(request.POST.get("password", "")) > 128:
        raise PermissionDenied
    state = social.begin(provider, action, browser, owner, request.POST.get("password", ""))
    return render(request, "accounts/social_check.html", dict(
        state=state, provider=provider, label=SocialIdentity.Provider(provider).label, action=action),
        status=200 if state else 400)


@sandbox
@sensitive_post_parameters()
@require_POST
def approve(request, provider):
    browser, owner = local(request)
    actor = social.complete(provider, request.POST.get("state", ""), browser, owner,
                            request.POST.get("assertion", ""))
    if not actor:
        return render(request, "accounts/social_check.html", {}, status=400)
    if actor == "deleted":
        logout(request)
        return redirect("home")
    _forget_flow(request)
    _login(request, actor)
    request.session.cycle_key()
    return redirect("account_profile")
