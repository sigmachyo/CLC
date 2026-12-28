from django import forms
from django.core.exceptions import ValidationError
from django.http import Http404
from django.middleware.csrf import rotate_token
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from . import staff_recovery as recovery
from .forms import LoginForm
from .policy import valid_session
from .staff import FactorForm, PROOF, SESSION, cookie, protected, session_id
from .views import _auth_page

REPLACEMENT = "__Host-kclc-replacement"


class RecoveryForm(LoginForm):
    backup = forms.CharField(label="Резервный код", max_length=32, min_length=32,
                             widget=forms.PasswordInput(attrs={"autocomplete": "off"}))


class CodesForm(FactorForm):
    operation = forms.ChoiceField(label="Действие", choices=[
        ("generate", "Создать 10 новых кодов"), ("revoke", "Отозвать все коды")])
    confirm = forms.BooleanField(label="Завершить все сеансы сотрудника и отменить прежние коды")


def clear(response):
    for name in (PROOF, SESSION, REPLACEMENT):
        response.delete_cookie(name)
    return response


@protected
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def codes(request):
    now = timezone.now()
    session = valid_session(session_id(request), now, high_risk=True)
    if not session or not recovery.eligible(session.staff, now):
        raise Http404
    form = CodesForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        values = recovery.manage_codes(session.pk, form.cleaned_data["operation"], form.cleaned_data["code"])
        if values is not None:
            rotate_token(request)
            return clear(render(request, "accounts/backup.html", {"values": values}))
        form.add_error(None, "Не удалось подтвердить действие. Проверьте код и права.")
    return _auth_page(request, "Резервные коды", form,
                      "Введите новый код TOTP. Старые резервные коды перестанут действовать. "
                      "После изменения потребуется войти заново.", action="Подтвердить")


@protected
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def recover(request):
    form = RecoveryForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            result = recovery.begin(form.cleaned_data["email"], form.cleaned_data["password"],
                                    form.cleaned_data["backup"], request.META.get("REMOTE_ADDR", ""))
        except ValidationError:
            result = None
        if result:
            token, secret = result
            rotate_token(request)
            response = render(request, "accounts/replace.html", {"secret": secret, "form": FactorForm()})
            return cookie(clear(response), REPLACEMENT, token, 300)
        form.add_error(None, "Восстановление недоступно. Проверьте данные или обратитесь к ответственному сотруднику.")
    return _auth_page(request, "Замена приложения для кодов", form,
                      "После проверки пароля и резервного кода прежний TOTP и сеансы сотрудника будут отключены. "
                      "Подготовьте новое приложение. Для ключей доступа обратитесь к ответственному сотруднику.",
                      action="Начать замену")


@protected
@sensitive_post_parameters()
@require_POST
def replace(request):
    form = FactorForm(request.POST)
    if form.is_valid():
        if recovery.finish(request.COOKIES.get(REPLACEMENT, ""), form.cleaned_data["code"]):
            rotate_token(request)
            return clear(render(request, "accounts/replace.html", {"done": True}))
        form.add_error(None, "Код не принят или время истекло. При необходимости используйте другой резервный код.")
    return render(request, "accounts/replace.html", {"form": form})
