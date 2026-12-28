from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404,redirect,render
from django.views.decorators.http import require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected,session_id
from apps.registration.models import Admission
from . import pricing


@protected
@require_http_methods(["GET","POST"])
def manage(request,uid,kind=None,pk=0):
    if not settings.ENABLE_FINANCE_SANDBOX or pk>2**63-1:
        raise Http404
    pricing.guard()
    key=session_id(request)
    policy=get_object_or_404(Admission.objects.select_related("occurrence__event"),
        occurrence__public_id=uid,occurrence__event__registration_mode="paid")
    editor(key,["pricing.manage"],event_id=policy.occurrence.event_id)
    if not kind:
        if request.method!="GET":
            raise Http404
        rates=list(policy.rates.all())
        for rate in rates:
            rate.label=pricing.rubles(rate.amount)
        return render(request,"billing/pricing.html",dict(policy=policy,rates=rates,promos=policy.promotions.all()))
    if kind not in pricing.FORMS:
        raise Http404
    cls=pricing.FORMS[kind]
    item=get_object_or_404(cls.Meta.model,admission=policy,pk=pk) if pk else cls.Meta.model(admission=policy)
    form=cls(request.POST if request.method=="POST" else None,instance=item,policy=policy)
    if form.is_valid():
        try:
            pricing.update(key,policy,kind,pk,request.POST)
            return redirect("pricing",uid=uid)
        except ValidationError as error:
            form.add_error(None,error)
    return render(request,"billing/rate.html",dict(policy=policy,form=form,kind=kind),
                  status=400 if request.method=="POST" else 200)


@protected
@require_http_methods(["GET"])
def payments(request,uid):
    from django.core.paginator import Paginator
    from django.db.models import Count,Exists,OuterRef
    from .models import PaymentCheck

    pricing.guard()
    policy=get_object_or_404(Admission.objects.select_related("occurrence__event"),occurrence__public_id=uid)
    from .ledger import summary
    session,permissions=editor(session_id(request),["finance.view","finance.reconcile","finance.export"],event_id=policy.occurrence.event_id)
    if "finance.view" not in permissions:
        return redirect("payment_reconcile" if "finance.reconcile" in permissions else "payment_export",uid=uid)
    rows=policy.orders.filter(amount__gt=0).select_related("attempt").annotate(
        size=Count("lines"),conflict=Exists(PaymentCheck.objects.filter(
            attempt__order_id=OuterRef("pk"),result="conflict"))).order_by("-created_at","pk")
    states={"pending":"Ожидание","confirmed":"Подтверждён","failed":"Отказ","review":"Проверка"}
    selected=request.GET.get("state","")
    if selected in states:
        rows=rows.filter(state=selected)
    elif selected:
        raise Http404
    page=Paginator(rows,25).get_page(request.GET.get("page"))
    for item in page:
        item.label=pricing.rubles(item.amount)
        item.status=states[item.state]
    return render(request,"billing/payments.html",dict(page=page,policy=policy,states=states,selected=selected,
        totals=summary(policy),can_export=session.method=="webauthn" and "finance.export" in permissions,can_reconcile="finance.reconcile" in permissions))


@protected
@require_http_methods(["GET"])
def payment_index(request):
    from django.core.exceptions import PermissionDenied
    from django.core.paginator import Paginator
    from django.utils import timezone
    from apps.accounts.mfa import current_grants
    from apps.accounts.policy import valid_session

    pricing.guard()
    now=timezone.now()
    session=valid_session(session_id(request),now)
    if not session:
        raise PermissionDenied
    grants=current_grants(session.staff,now).filter(capability__in=["finance.view","finance.reconcile","finance.export"])
    if session.method!="webauthn" or not valid_session(session.pk,now,high_risk=True):
        grants=grants.exclude(capability="finance.export")
    if not grants.exists():
        raise PermissionDenied
    rows=Admission.objects.select_related("occurrence__event").filter(occurrence__event__registration_mode="paid")
    if not grants.filter(scope_type="global").exists():
        rows=rows.filter(occurrence__event_id__in=grants.filter(scope_type="event").values("event_id"))
    page=Paginator(rows.order_by("-occurrence__effective_start_at","pk"),25).get_page(request.GET.get("page"))
    return render(request,"billing/payment_index.html",dict(page=page))


@protected
@require_http_methods(["GET","POST"])
def reconcile(request,uid):
    from django import forms
    from . import ledger

    class Document(forms.Form):
        document=forms.UUIDField(label="Номер документа тестового реестра")

    pricing.guard()
    policy=get_object_or_404(Admission.objects.select_related("occurrence__event"),occurrence__public_id=uid)
    key=session_id(request)
    editor(key,["finance.reconcile"],event_id=policy.occurrence.event_id)
    form=Document(request.POST if request.method=="POST" else None)
    result=None
    if form.is_valid():
        try:
            result=ledger.reconcile(key,policy,form.cleaned_data["document"])
        except ValidationError as error:
            form.add_error(None,error)
    return render(request,"billing/reconcile.html",dict(policy=policy,form=form,result=result),
        status=400 if form.errors else 200)


@protected
@require_http_methods(["GET","POST"])
def export(request,uid):
    from django.http import HttpResponse
    from django.utils import timezone
    from . import exports

    policy=get_object_or_404(Admission.objects.select_related("occurrence__event"),occurrence__public_id=uid)
    key=session_id(request)
    exports.authorize(key,policy)
    today=timezone.localdate()
    post=request.POST if request.method=="POST" else None
    form=exports.Period(post,initial={"first":today.replace(day=1),"last":today})
    context=dict(policy=policy,form=form)
    try:
        if post is not None and post.get("action")=="confirm":
            payload=exports.confirm(key,policy,post.get("token",""),post.get("credential",""))
            response=HttpResponse(payload,content_type="text/csv; charset=utf-8")
            response["Content-Disposition"]='attachment; filename="kclc-sandbox.csv"'
            return response
        if form.is_valid():
            context.update(exports.review(key,policy,**form.cleaned_data))
    except ValidationError as error:
        context["errors"]=error.messages
    return render(request,"billing/export.html",context,status=400 if post is not None and "token" not in context else 200)
