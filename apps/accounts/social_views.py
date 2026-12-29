"""Loopback-only test harness. These routes never redirect to an external site."""
from django.core.exceptions import PermissionDenied
from django.contrib.auth import logout
from django.http import Http404
from django.shortcuts import render, redirect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_http_methods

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


@sandbox
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def contact(request):
    from uuid import uuid4, UUID
    from .forms import EmailForm, CodeForm
    from .verification import issue_signup
    from apps.core.otp import guidance
    browser, owner = local(request)
    if (not owner or not social.enabled() or not social.valid_owner(owner)
            or owner.has_usable_password() or owner.emails.exists()):
        raise Http404
    provider = owner.social_identities.values_list("provider", flat=True).first()
    if not provider:
        raise Http404
    social.guard(provider)
    ref = request.session.get("contact_proof")
    if ref and (ref["owner"] != owner.pk or ref["version"] != owner.auth_version):
        ref = None
    post = request.POST if request.method == "POST" else None
    if post is not None and "restart" in post:
        request.session.pop("contact_proof", None)
        return redirect("social_contact")
    form = CodeForm(post) if ref else EmailForm(post)
    if form.is_valid():
        if not ref:
            address = form.cleaned_data["email"].lower()
            if not address.endswith("@example.invalid"):
                form.add_error("email", "Укажите адрес в домене example.invalid.")
            else:
                flow = UUID(request.session.setdefault("contact_flow", str(uuid4())))
                pk = issue_signup(address, flow_id=flow)
                if pk:
                    request.session["contact_proof"] = dict(owner=owner.pk, version=owner.auth_version,
                                                            flow=str(flow), pk=str(pk))
                    return redirect("social_contact")
                form.add_error(None, "Повторите попытку через минуту.")
        else:
            actor = social.confirm_contact(owner, UUID(ref["flow"]), UUID(ref["pk"]),
                form.cleaned_data["code"], provider, post.get("assertion", ""))
            if actor:
                request.session.pop("contact_proof", None)
                request.session.pop("contact_flow", None)
                _login(request, actor)
                request.session.cycle_key()
                return redirect("account_profile")
            form.add_error(None, "Не удалось подтвердить адрес. Проверьте коды или начните заново.")
    return render(request, "accounts/contact.html", dict(
        form=form, verifying=bool(ref), issuer=SocialIdentity.Provider(provider).label,
        delivery=guidance("accounts.verificationchallenge", ref["pk"]) if ref else ""),
        status=400 if form.errors else 200)
