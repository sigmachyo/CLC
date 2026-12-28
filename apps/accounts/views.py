"""Actual SSR user flow, explicitly gated to synthetic test accounts/local email.
No registration data is collected on production until legal/integration gates.
"""
from functools import wraps
from uuid import UUID,uuid4
from django.conf import settings
from django.contrib.auth import authenticate,login,logout
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import render,redirect
from django.utils import timezone
from django.views.decorators.http import require_http_methods,require_POST
from .forms import EmailForm,CodeForm,SetPasswordForm,LoginForm,ProfileForm,DeleteForm
from .models import Account,StaffAccess,VerificationChallenge
from .verification import issue_signup,verify_signup,complete_signup,take_login_budget

def sandbox(view):
    @wraps(view)
    def wrapped(request,*args,**kwargs):
        if not settings.ENABLE_LOCAL_AUTH_SANDBOX or settings.EMAIL_BACKEND!="django.core.mail.backends.locmem.EmailBackend":
            raise Http404
        return view(request,*args,**kwargs)
    return wrapped

def _flow(request):
    try:
        return UUID(request.session["kclc_signup_flow"])
    except (KeyError,ValueError,TypeError):
        return None

def _challenge(request):
    try:
        return UUID(request.session["kclc_signup_challenge"])
    except (KeyError,ValueError,TypeError):
        return None

def _auth_page(request,title,form,description="",action="Продолжить",**context):
    return render(request,"accounts/form.html",dict(title=title,form=form,description=description,
        action=action,**context))

def _login(request,account):
    login(request,account,backend="apps.accounts.backends.SandboxEmailBackend")
    request.session["kclc_issued_at"]=int(timezone.now().timestamp())
    request.session["kclc_auth_version"]=account.auth_version
    request.session.set_expiry(86400)

def _forget_flow(request):
    for key in ("kclc_signup_flow","kclc_signup_challenge","kclc_signup_verified"):
        request.session.pop(key,None)

@sandbox
@require_http_methods(["GET","POST"])
def signup(request):
    if request.user.is_authenticated: return redirect("account_profile")
    form=EmailForm(request.POST if request.method=="POST" else None)
    if request.method=="POST" and form.is_valid():
        flow=_flow(request)
        if flow is None:
            request.session.cycle_key()
            flow=uuid4()
            request.session["kclc_signup_flow"]=str(flow)
        try:
            cid=issue_signup(form.cleaned_data["email"],flow_id=flow)
        except ValidationError:
            form.add_error("email","Некорректный адрес.")
        else:
            if cid:
                request.session["kclc_signup_challenge"]=str(cid)
                request.session.pop("kclc_signup_verified",None)
            if cid or _challenge(request):
                return redirect("account_verify")
            form.add_error(None,"Повторите попытку позже.")
    return _auth_page(request,"Создать аккаунт",form,"Укажите почту для подтверждения. Имя и телефон можно добавить позже.",action="Получить код")

@sandbox
@require_http_methods(["GET","POST"])
def verify(request):
    if request.user.is_authenticated: return redirect("account_profile")
    flow,cid=_flow(request),_challenge(request)
    if not flow or not cid: return redirect("account_signup")
    form=CodeForm(request.POST if request.method=="POST" else None)
    if request.method=="POST" and form.is_valid():
        if verify_signup(cid,flow_id=flow,code=form.cleaned_data["code"]):
            request.session["kclc_signup_verified"]=True
            return redirect("account_set_password")
        form.add_error(None,"Код неверный или срок его действия истёк.")
    return _auth_page(request,"Подтвердите почту",form,"Введите код, полученный в письме. Код действует 10 минут.",action="Подтвердить",resend=True)

@sandbox
@require_http_methods(["GET","POST"])
def set_password(request):
    if request.user.is_authenticated: return redirect("account_profile")
    flow,cid=_flow(request),_challenge(request)
    if not flow or not cid or not request.session.get("kclc_signup_verified"):
        return redirect("account_signup")
    form=SetPasswordForm(request.POST if request.method=="POST" else None)
    if request.method=="POST" and form.is_valid():
        try: account=complete_signup(cid,flow_id=flow,password=form.cleaned_data["password"])
        except ValidationError as exc:
            form.add_error("password",exc)
        else:
            if account is not None:
                _forget_flow(request)
                _login(request,account)
                return redirect("account_profile")
            _forget_flow(request)
            return redirect("account_login")
    return _auth_page(request,"Создайте пароль",form,"Пароль нужен для последующих входов.",action="Создать аккаунт")

@sandbox
@require_http_methods(["GET","POST"])
def signin(request,uid=None):
    if uid is not None and (not settings.ENABLE_REGISTRATION_SANDBOX or not request.is_secure()):
        raise Http404
    def destination():
        return redirect("guest_start",uid=uid) if uid else redirect("account_profile")
    if request.user.is_authenticated:
        return destination()
    form=LoginForm(request.POST if request.method=="POST" else None)
    if request.method=="POST" and form.is_valid():
        account=authenticate(request,email=form.cleaned_data["email"],password=form.cleaned_data["password"])
        if account:
            _forget_flow(request)
            _login(request,account)
            return destination()
        form.add_error(None,"Не удалось войти. Проверьте данные или повторите попытку позже.")
    return _auth_page(request,"Войти",form,action="Войти",register=True)

@sandbox
@require_POST
def signout(request):
    logout(request)
    return redirect("home")

@sandbox
@require_http_methods(["GET","POST"])
def profile(request):
    if not request.user.is_authenticated: return redirect("account_login")
    fields=("first_name","last_name","phone")
    form=ProfileForm(request.POST if request.method=="POST" else None,
        initial={field:getattr(request.user,field) for field in fields})
    if request.method=="POST" and form.is_valid():
        with transaction.atomic():
            account=Account.objects.select_for_update().filter(pk=request.user.pk,is_active=True,
                auth_version=request.session.get("kclc_auth_version")).first()
            if account is None:
                logout(request)
                return redirect("account_login")
            for field in fields: setattr(account,field,form.cleaned_data[field])
            account.save(update_fields=list(fields))
        return redirect("account_profile")
    return render(request,"accounts/profile.html",{"form":form,"email":request.user.emails.filter(verified_at__isnull=False).values_list("email",flat=True).first()})

@sandbox
@require_http_methods(["GET","POST"])
def delete_profile(request):
    if not request.user.is_authenticated: return redirect("account_login")
    form=DeleteForm(request.POST if request.method=="POST" else None)
    if request.method=="POST" and form.is_valid():
        # A Staff account requires organizational revocation and retained audit, not this sandbox.
        email=request.user.emails.filter(verified_at__isnull=False).values_list("email",flat=True).first()
        if not take_login_budget(email) or not request.user.check_password(form.cleaned_data["password"]):
            form.add_error(None,"Не удалось подтвердить действие.")
        else:
            with transaction.atomic():
                account=Account.objects.select_for_update().filter(pk=request.user.pk,is_active=True,
                    auth_version=request.session.get("kclc_auth_version")).first()
                if not account or StaffAccess.objects.filter(account=account).exists():
                    form.add_error(None,"Удаление сейчас недоступно.")
                else:
                    # AccountBooking links cascade. Independent bookings and transaction records remain.
                    emails=list(account.emails.values_list("email",flat=True))
                    VerificationChallenge.objects.filter(email__in=emails).delete()
                    account.delete()
                    logout(request)
                    return redirect("home")
    return _auth_page(request,"Удалить аккаунт",form,"Личные данные тестового аккаунта будут удалены. Эта операция необратима.",action="Удалить аккаунт")


@sandbox
@require_http_methods(["GET", "POST"])
def recover(request):
    from .recovery import request_reset

    form = EmailForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        flow = uuid4()
        address = form.cleaned_data["email"]
        try:
            request_reset(address, flow, request.META.get("REMOTE_ADDR", ""))
        except ValidationError:
            form.add_error("email", "Проверьте адрес.")
        else:
            request.session.cycle_key()
            request.session["reset_flow"] = str(flow)
            return redirect("reset")
    return _auth_page(request, "Восстановление пароля", form, action="Получить код")


@sandbox
@require_http_methods(["GET", "POST"])
def reset(request):
    from .forms import ResetForm
    from .recovery import finish_reset

    if "reset_flow" not in request.session:
        return redirect("recover")
    flow = request.session["reset_flow"]
    form = ResetForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        if finish_reset(UUID(flow), form.cleaned_data["code"], form.cleaned_data["password"]):
            logout(request)
            return redirect("account_login")
        form.add_error(None, "Код неверен или недействителен. Попробуйте ещё раз или запросите новый.")
    return _auth_page(request, "Новый пароль", form,
                      "Если восстановление доступно, код придёт на почту. Он действует 10 минут.",
                      action="Изменить пароль", recovery=True)
