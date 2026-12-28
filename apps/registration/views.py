from functools import wraps
from uuid import uuid4, UUID

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from apps.events.models import EventOccurrence
from . import services
from .models import Admission, GuestProof, Booking


def gated(view):
    @wraps(view)
    def wrapper(request,*args,**kwargs):
        if not settings.ENABLE_REGISTRATION_SANDBOX or not request.is_secure():
            raise Http404
        services.guard()
        return view(request,*args,**kwargs)
    return wrapper


def browser(request):
    if "guest_browser" not in request.session:
        request.session.cycle_key()
        request.session["guest_browser"]=str(uuid4())
    return UUID(request.session["guest_browser"])


class Conditions(forms.ModelForm):
    version=forms.IntegerField(widget=forms.HiddenInput,min_value=0,max_value=2**31-1)
    confirm=forms.BooleanField(label="Подтверждаю условия тестовой регистрации")

    class Meta:
        model=Admission
        fields=("enabled","named","capacity","per_booking","opens_at","closes_at")
        labels=dict(enabled="Открыть запись в указанный период",named="Именная запись",
                    capacity="Вместимость (пусто — без технического лимита)",per_booking="За одну операцию",
                    opens_at="Начало регистрации",closes_at="Конец регистрации")
        widgets={field:forms.DateTimeInput(format="%Y-%m-%dT%H:%M",attrs={"type":"datetime-local"})
                 for field in ("opens_at","closes_at")}


@protected
@gated
@require_http_methods(["GET","POST"])
def manage(request,uid):
    row=get_object_or_404(EventOccurrence.objects.select_related("event"),public_id=uid,event__registration_mode="free")
    key=session_id(request)
    _,grants=editor(key,["registration.view","registration.manage"],event_id=row.event_id)
    policy=Admission.objects.filter(occurrence=row).first()
    form=Conditions(request.POST if request.method=="POST" else None,instance=policy,
        initial={"version":policy.generation} if policy else dict(version=0,opens_at=timezone.now(),
            closes_at=row.effective_start_at))
    if form.is_valid():
        values=form.cleaned_data.copy()
        values.pop("confirm")
        try:
            services.configure(key,row,**values)
            return redirect("cms_admission",uid=uid)
        except ValidationError as error:
            form.add_error(None,error)
    return render(request,"registration/manage.html",dict(meeting=row,form=form,edit="registration.manage" in grants,
        count=services.active_count(policy) if policy else 0),status=400 if request.method=="POST" else 200)


class Start(forms.Form):
    email=forms.EmailField(label="Тестовая почта оформителя",max_length=254,
                           widget=forms.EmailInput(attrs={"placeholder":"guest@example.invalid"}))
    quantity=forms.IntegerField(label="Число участников",min_value=1,max_value=10,initial=1)


class Code(forms.Form):
    code=forms.RegexField(regex=r"^[0-9]{8}$",max_length=8,label="Код из восьми цифр",widget=forms.TextInput(
        attrs={"inputmode":"numeric","autocomplete":"one-time-code"}))


class Person(forms.Form):
    first_name=forms.CharField(label="Имя",max_length=80)
    last_name=forms.CharField(label="Фамилия",max_length=80)


@sensitive_post_parameters()
@gated
@require_http_methods(["GET","POST"])
def start(request,uid):
    policy=get_object_or_404(Admission.objects.select_related("occurrence__event"),occurrence__public_id=uid,
        occurrence__event__status="published",occurrence__event__registration_mode="free")
    if not services.available(policy):
        return render(request,"registration/closed.html",status=409)
    form=Start(request.POST if request.method=="POST" else None)
    if form.is_valid():
        try:
            proof=services.request_code(policy,browser(request),**form.cleaned_data)
            if proof:
                return redirect("guest_proof",pk=proof)
            form.add_error(None,"Слишком много попыток. Повторите позже.")
        except ValidationError as error:
            form.add_error(None,error)
    return render(request,"registration/start.html",dict(form=form,policy=policy),
                  status=400 if form.errors else 200)


@sensitive_post_parameters()
@gated
@require_http_methods(["GET","POST"])
def verify(request,pk):
    client=browser(request)
    proof=get_object_or_404(GuestProof,pk=pk,owner_digest=services.owner(client),used_at=None)
    if proof.verified_at:
        return redirect("guest_finish",pk=pk)
    form=Code(request.POST if request.method=="POST" else None)
    if form.is_valid():
        if services.verify(pk,client,form.cleaned_data["code"]):
            return redirect("guest_finish",pk=pk)
        form.add_error(None,"Код не подошёл или истёк.")
    return render(request,"registration/verify.html",dict(form=form,proof=proof),status=400 if form.errors else 200)


@sensitive_post_parameters()
@gated
@require_http_methods(["GET","POST"])
def finish(request,pk):
    client=browser(request)
    proof=get_object_or_404(GuestProof.objects.select_related("admission__occurrence__event"),pk=pk,
        owner_digest=services.owner(client),verified_at__isnull=False,expires_at__gt=timezone.now())
    if proof.used_at:
        return redirect("guest_receipt",pk=get_object_or_404(Booking,operation=pk).pk)
    policy=proof.admission
    if proof.generation!=policy.generation or proof.occurrence_revision!=policy.occurrence.revision or not services.available(policy,proof.quantity):
        return render(request,"registration/closed.html",status=409)
    post=request.POST if request.method=="POST" else None
    people=[Person(post,prefix=f"person-{i}") for i in range(proof.quantity)] if policy.named else []
    errors=[]
    if post is not None and all(person.is_valid() for person in people):
        try:
            rows=[person.cleaned_data for person in people] if people else [{} for _ in range(proof.quantity)]
            booking=services.complete(pk,client,rows,consent=post.get("consent"))
            return redirect("guest_receipt",pk=booking.pk)
        except ValidationError as error:
            errors=error.messages
    return render(request,"registration/finish.html",dict(proof=proof,people=people,terms=services.TERMS,errors=errors),
                  status=400 if post is not None else 200)


@gated
@require_http_methods(["GET","POST"])
def receipt(request,pk):
    client=browser(request)
    booking=get_object_or_404(Booking.objects.select_related("admission__occurrence__event"),
        pk=pk,owner_digest=services.owner(client),access_until__gt=timezone.now())
    errors=[]
    if request.method=="POST":
        try:
            if not request.POST.get("confirm"):
                raise ValidationError("Подтвердите отмену.")
            services.cancel(pk,UUID(request.POST.get("participant","")),client)
            return redirect("guest_receipt",pk=pk)
        except ValueError:
            raise Http404
        except ValidationError as error:
            errors=error.messages
    return render(request,"registration/receipt.html",dict(booking=booking,errors=errors),
                  status=400 if errors else 200)
