from functools import wraps
from uuid import UUID

from django import forms
from django.core.exceptions import ValidationError
from django.http import Http404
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


def revoke(request):
    StaffSession.objects.filter(pk=session_id(request), revoked_at=None).update(revoked_at=timezone.now())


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
    return _auth_page(request, "Вход для сотрудников", form)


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
    return render(request, "accounts/staff.html", {"grants": grants[:100], "limited": len(grants) > 100})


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
