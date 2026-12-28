from django.conf import settings
from functools import wraps
from uuid import UUID

from django import forms
from django.core.exceptions import ValidationError
from django.http import Http404
from django.db import transaction
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST, require_GET

from . import mfa
from .forms import LoginForm
from .models import StaffSession
from .policy import HIGH_RISK, valid_session
from .views import sandbox, _auth_page

SESSION = "__Host-kclc-staff"
PROOF = "__Host-kclc-proof"


def protected(view):
    @sandbox
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.is_secure():
            raise Http404
        return view(request, *args, **kwargs)
    return wrapper


def cookie(response, name, value, age):
    response.set_cookie(name, str(value), max_age=age, secure=True, httponly=True, samesite="Strict")
    return response


class FactorForm(forms.Form):
    code = forms.RegexField(r"^[0-9]{6}$", label="Код из приложения", max_length=6,
                            widget=forms.PasswordInput(attrs={"inputmode": "numeric",
                                                              "autocomplete": "one-time-code"}))


def session_id(request):
    try:
        return UUID(request.COOKIES.get(SESSION, ""))
    except ValueError:
        return None


@transaction.atomic
def revoke(request):
    session = StaffSession.objects.select_for_update().filter(pk=session_id(request), revoked_at=None).first()
    if session:
        session.revoked_at = timezone.now()
        session.save(update_fields=["revoked_at"])
        mfa.audit(session.staff.account, "staff.logout")


@protected
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def signin(request):
    form = LoginForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            result = mfa.begin(
                form.cleaned_data["email"], form.cleaned_data["password"], request.META.get("REMOTE_ADDR", ""))
        except ValidationError:
            result = None
        if result:
            token, secret = result
            if isinstance(secret, dict):
                return passkey_page(request, token, secret)
            rotate_token(request)
            response = render(request, "accounts/factor.html", {"secret": secret, "form": FactorForm()})
            return cookie(response, PROOF, token, 300)
        form.add_error(None, "Вход недоступен. Проверьте данные или повторите попытку позже.")
    return _auth_page(request, "Вход для сотрудников", form, staff_login=True)


@protected
@sensitive_post_parameters()
@require_POST
def verify(request):
    form = FactorForm(request.POST)
    if form.is_valid():
        key = mfa.confirm(request.COOKIES.get(PROOF, ""), form.cleaned_data["code"])
        if key:
            revoke(request)
            rotate_token(request)
            response = redirect("staff_home")
            response.delete_cookie(PROOF)
            return cookie(response, SESSION, key, 28800)
        form.add_error(None, "Код не принят. Проверьте время в приложении или войдите заново.")
    return render(request, "accounts/factor.html", {"form": form})


@protected
@require_GET
def home(request):
    now = timezone.now()
    session = valid_session(session_id(request), now)
    if not session:
        return redirect("staff_login")
    grants = mfa.current_grants(session.staff, now)
    if now - session.last_activity_at >= timezone.timedelta(minutes=15):
        grants = grants.exclude(capability__in=HIGH_RISK)
    grants = list(grants.order_by("capability", "pk")[:101])
    if not grants:
        return redirect("staff_login")
    return render(request, "accounts/staff.html", {"grants": grants[:100], "limited": len(grants) > 100,
        "payments": settings.ENABLE_FINANCE_SANDBOX and any(
            g.capability in ("finance.view","finance.reconcile") or
            (g.capability=="finance.export" and session.method=="webauthn") for g in grants),
        "events": any(g.capability.startswith("event.") and g.scope_type != "occurrence" for g in grants),
        "desk": any(g.capability in ("checkin.scan","checkin.lookup","checkin.correct","desk.register") for g in grants),
        "live": any(g.capability.startswith("live.") for g in grants),
        "library": any(g.capability.startswith("media.") for g in grants),
        "modules": {g.capability.split(".")[0] for g in grants},
        "pages": any(g.capability.startswith("content.") for g in grants),
        "keys": session.method == "webauthn" and now - session.last_activity_at < timezone.timedelta(minutes=15),
        "backup": session.method == "totp" and now - session.last_activity_at < timezone.timedelta(minutes=15) and not session.staff.grants.filter(capability__in=HIGH_RISK, revoked_at=None).exists(),
        "journal": session.method == "webauthn" and any(g.capability == "audit.view" for g in grants),
        "manage": session.method == "webauthn" and any(g.capability == "access.manage" for g in grants)})


@protected
@require_POST
def signout(request):
    revoke(request)
    response = redirect("staff_login")
    response.delete_cookie(SESSION)
    response.delete_cookie(PROOF)
    return response


def passkey_page(request, token, options):
    rotate_token(request)
    response = render(request, "accounts/passkey.html", {"options": options, "register": "user" in options})
    return cookie(response, PROOF, token, 90)


@protected
@sensitive_post_parameters()
@require_POST
def passkey(request):
    from .passkeys import finish

    result = finish(request.COOKIES.get(PROOF, ""), request.POST.get("credential"))
    if isinstance(result, tuple):
        return passkey_page(request, *result)
    if not result:
        response = render(request, "accounts/passkey.html", status=403)
    else:
        revoke(request)
        rotate_token(request)
        response = cookie(redirect("staff_home"), SESSION, result, 28800)
    response.delete_cookie(PROOF)
    return response


@protected
@require_http_methods(["GET", "POST"])
def manage(request):
    import json
    from webauthn import options_to_json
    from . import grants

    now = timezone.now()
    session = grants.manager(session_id(request), now)
    if not session:
        raise Http404

    class GrantForm(forms.Form):
        target_id = forms.UUIDField(label="Идентификатор назначенного сотрудника")
        source_id = forms.TypedChoiceField(label="Разрешение и область", coerce=int)
        revoke = forms.TypedChoiceField(label="Действие", choices=[("0", "Выдать"), ("1", "Отозвать")],
                                        coerce=lambda value: value == "1")
        hours = forms.IntegerField(label="Срок в часах при выдаче", min_value=1, max_value=720, initial=8)
        reason = forms.ChoiceField(label="Основание", choices=list(grants.REASONS.items()))
        confirmed = forms.BooleanField(label="Полномочия сотрудника проверены")

    form = GrantForm(request.POST if request.method == "POST" else None)
    choices = []
    for source in grants.sources(session, now).order_by("capability", "pk")[:100]:
        scope = "весь сайт"
        if source.event_id:
            scope = f"событие №{source.event_id}"
        if source.occurrence_id:
            scope = f"проведение №{source.occurrence_id}"
        choices.append((source.pk, f"{source.capability} · {scope}"))
    form.fields["source_id"].choices = choices
    if form.is_valid():
        data = form.cleaned_data.copy()
        data.pop("confirmed")
        result = grants.prepare(session.pk, **data)
        if result:
            intent, options = result
            return render(request, "accounts/passkey.html", {
                "options": json.loads(options_to_json(options)), "intent": intent,
                "scope": dict(choices)[intent.source_id], "reason": grants.REASONS[intent.reason]})
        form.add_error(None, "Проверьте назначение, срок и наличие разрешения. Изменений нет.")
    return _auth_page(request, "Временные разрешения", form,
                      "Можно отозвать только выданное вами разрешение. Изменение завершит сеансы сотрудника.",
                      action="Проверить изменение")


@protected
@sensitive_post_parameters()
@require_POST
def grant_confirm(request):
    from . import grants

    key = grants.apply(session_id(request), request.POST.get("credential"))
    if not key:
        return render(request, "accounts/grant_result.html", status=403)
    rotate_token(request)
    return cookie(render(request, "accounts/grant_result.html", {"saved": True}), SESSION, key, 28800)
