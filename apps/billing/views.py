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
