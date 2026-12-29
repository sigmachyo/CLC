"""Single-account support: exact verified address, no profile access or impersonation."""
import json
from datetime import timedelta

from django import forms
from django.core import signing
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction
from django.shortcuts import render,redirect
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from webauthn import options_to_json
from webauthn.helpers.exceptions import WebAuthnException

from .editorial import editor
from .mfa import audit
from .models import Account,StaffAccess,StaffPasskey,SupportAudit
from .passkeys import assertion_options,verify_assertion
from .policy import valid_session
from .staff import protected,session_id
from .verification import normalize_email,_take_bucket,_digest


class Lookup(forms.Form):
    email=forms.EmailField(label="Точный подтверждённый адрес",max_length=254)
    reason=forms.ChoiceField(label="Основание",choices=[
        ("","Выберите основание"),("help","Запрос владельца"),("security","Проверка безопасности")])

    def clean_email(self):
        value=normalize_email(self.cleaned_data["email"])
        if not value.endswith("@example.invalid"):
            raise ValidationError("Только адреса в домене example.invalid.")
        return value


def authorize(key,write=False):
    session=valid_session(key,timezone.now(),high_risk=True)
    if not session or session.method!="webauthn":
        raise PermissionDenied
    session,grants=editor(key,["account.support"],write=write)
    return session,grants["account.support"]


@transaction.atomic
def lookup(key,email,reason):
    form=Lookup({"email":email,"reason":reason})
    if not form.is_valid():
        raise ValidationError("Проверьте адрес и основание.")
    session,grant=authorize(key,True)
    actor=session.staff.account
    if not _take_bucket(_digest("support",actor.public_id),timezone.now(),10,timedelta(minutes=1)):
        raise ValidationError("Лимит запросов исчерпан. Повторите позже.")
    target=Account.objects.filter(emails__email=form.cleaned_data["email"],emails__verified_at__isnull=False,
        staff_access=None).exclude(pk=actor.pk).only("public_id","is_active","support_blocked_at","auth_version").first()
    audit(actor,"support.lookup")
    entry=SupportAudit.objects.create(actor=actor.public_id,subject=target.public_id if target else None,
        action="lookup",reason=reason)
    if not target or (not target.is_active and not target.support_blocked_at):
        return {"missing":True}
    result=dict(masked=email[0]+"…@example.invalid",blocked=bool(target.support_blocked_at),found=True)
    if reason=="security":
        options=assertion_options(session.staff)
        if not options:
            return result
        data=dict(entry=str(entry.pk),version=target.auth_version,grant=grant.pk,revision=grant.revision,
            identity=_digest("support-target",entry.pk,form.cleaned_data["email"]),
            challenge=options.challenge.hex(),action="unblock" if target.support_blocked_at else "block")
        result.update(token=signing.dumps(data,salt=f"support.{key}"),options=json.loads(options_to_json(options)))
    return result


@transaction.atomic
def confirm(key,token,credential):
    session,grant=authorize(key,True)
    actor=session.staff.account
    try:
        data=signing.loads(token,salt=f"support.{key}",max_age=90)
    except signing.BadSignature:
        raise ValidationError("Подтверждение устарело.")
    entry=SupportAudit.objects.filter(pk=data["entry"],actor=actor.public_id,reason="security",
        action="lookup",subject__isnull=False).first()
    if not entry or grant.pk!=data["grant"] or grant.revision!=data["revision"]:
        raise PermissionDenied
    try:
        if not credential or len(credential)>32768:
            raise ValueError
        verify_assertion(actor,session.staff,credential,bytes.fromhex(data["challenge"]))
    except (WebAuthnException,ValueError,TypeError,KeyError,IndexError,AttributeError,StaffPasskey.DoesNotExist):
        raise ValidationError("Проверка ключа не пройдена.")
    target=Account.objects.select_for_update().filter(public_id=entry.subject,auth_version=data["version"]).first()
    if (not target or target.pk==actor.pk or StaffAccess.objects.filter(account=target).exists()
        or not any(_digest("support-target",entry.pk,email)==data["identity"]
                   for email in target.emails.select_for_update().filter(verified_at__isnull=False).values_list("email",flat=True))):
        raise PermissionDenied
    if data["action"]=="block" and target.is_active:
        target.is_active=False
        target.support_blocked_at=timezone.now()
    elif data["action"]=="unblock" and target.support_blocked_at and not target.is_active:
        target.is_active=True
        target.support_blocked_at=None
    else:
        raise PermissionDenied
    target.auth_version+=1
    target.save(update_fields=["is_active","support_blocked_at","auth_version"])
    SupportAudit.objects.create(actor=actor.public_id,subject=target.public_id,action=data["action"],reason="security")
    audit(actor,"support."+data["action"])


@protected
@sensitive_post_parameters()
@require_http_methods(["GET","POST"])
def dashboard(request):
    key=session_id(request)
    authorize(key)
    post=request.POST if request.method=="POST" else None
    form=Lookup(post)
    context={"form":form}
    try:
        if post is not None and post.get("action")=="confirm":
            confirm(key,post.get("token",""),post.get("credential",""))
            return redirect("account_support")
        if form.is_valid():
            context.update(lookup(key,**form.cleaned_data))
            context["form"]=Lookup()
    except ValidationError as error:
        context["errors"]=error.messages
    return render(request,"accounts/support.html",context,
        status=400 if context["form"].errors or context.get("errors") else 200)
