from uuid import uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.http import HttpResponse,Http404
from django.shortcuts import render,redirect,get_object_or_404
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_GET

from apps.accounts.staff import protected,session_id
from apps.events.models import EventOccurrence
from . import desk,services,printing,tickets
from .models import Booking
from .views import gated,Person


def meeting(uid):
    return get_object_or_404(EventOccurrence.objects.select_related("admission","event"),
                             public_id=uid,admission__ticketed=True)


class Request(forms.Form):
    operation=forms.UUIDField(widget=forms.HiddenInput)
    version=forms.IntegerField(min_value=1,max_value=2**31-1,widget=forms.HiddenInput)
    quantity=forms.IntegerField(label="Участников",min_value=1,max_value=10)


@protected
@gated
@sensitive_post_parameters()
@require_http_methods(["GET","POST"])
def register(request,uid):
    row=meeting(uid)
    key=session_id(request)
    desk.permission(key,row,["desk.register"])
    post=request.POST if request.method=="POST" else None
    policy=row.admission
    form=Request(post,initial=dict(operation=uuid4(),version=policy.generation,quantity=1))
    errors=[]
    people=[]
    quantity=0
    if not policy.on_site or not desk.window(policy,row):
        return render(request,"registration/closed.html",status=409)
    if form.is_valid():
        values=form.cleaned_data
        quantity=values["quantity"]
        if quantity>policy.per_booking:
            form.add_error("quantity","Превышено допустимое число участников.")
            quantity=0
        else:
            confirm=post.get("step")=="confirm"
            if policy.named:
                people=[Person(post if confirm else None,prefix=f"person-{i}") for i in range(quantity)]
            if confirm and all(person.is_valid() for person in people):
                rows=[person.cleaned_data for person in people] if people else [{} for _ in range(quantity)]
                try:
                    booking=desk.register(key,row,values["operation"],values["version"],rows,post.get("consent"))
                    return redirect("desk_print",uid=uid,pk=booking.pk)
                except ValidationError as error:
                    errors=error.messages
    return render(request,"registration/onsite.html",dict(meeting=row,form=form,people=people,quantity=quantity,
        terms=services.TERMS,errors=errors),status=400 if errors or form.errors or any(p.errors for p in people) else 200)


@protected
@gated
@require_GET
def output(request,uid,pk,ticket=None):
    row=meeting(uid)
    session,_=desk.permission(session_id(request),row,["desk.register"])
    booking=get_object_or_404(Booking,pk=pk,admission=row.admission,channel="desk",staff_actor=session.staff.account.public_id,
                              access_until__gt=timezone.now())
    if ticket:
        item=get_object_or_404(tickets.Ticket,pk=ticket,participant__booking=booking)
        if not tickets.usable(item):
            raise Http404
        try:
            response=HttpResponse(printing.pdf(item),content_type="application/pdf")
        except (ValidationError,OSError):
            raise Http404
        response["Content-Disposition"]=f'attachment; filename="kclc-{item.number}.pdf"'
        return response
    return render(request,"registration/print.html",dict(booking=booking,meeting=row,
        participants=booking.participants.select_related("ticket")))


class Lookup(forms.Form):
    text=forms.CharField(label="Номер билета, имя или фамилия целиком",min_length=3,max_length=80)


class Correction(forms.Form):
    ticket=forms.UUIDField()
    version=forms.IntegerField(min_value=1,max_value=2**31-1)
    reason=forms.ChoiceField(choices=[("wrong_person","Ошибочно отмечен другой человек"),
                                      ("test_scan","Тестовое сканирование")])
    confirm=forms.BooleanField()


@sensitive_post_parameters()
@protected
@gated
@require_http_methods(["GET","POST"])
def lookup(request,uid):
    key=session_id(request)
    row=meeting(uid)
    _,grants=desk.permission(key,row,["checkin.lookup","checkin.correct"])
    post=request.POST if request.method=="POST" else None
    correction=post is not None and "ticket" in post
    form=Lookup(None if correction else post)
    context=dict(form=form,meeting=row,correct="checkin.correct" in grants)
    try:
        if correction:
            decision=Correction(post)
            if not decision.is_valid():
                raise ValidationError("Укажите основание и подтвердите исправление.")
            data=decision.cleaned_data
            desk.correct(key,row,data["ticket"],data["version"],data["reason"])
            context["corrected"]=True
        elif form.is_valid():
            context.update(searched=True,rows=desk.lookup(key,row,form.cleaned_data["text"]))
    except ValidationError as error:
        context["errors"]=error.messages
    return render(request,"registration/lookup.html",context,status=400 if form.errors or context.get("errors") else 200)
