from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404,redirect,render
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods,require_GET

from apps.registration.views import Person,browser,gated,participant_defaults
from apps.registration.services import owner
from apps.registration.account_checkout import check_owner
from apps.registration.models import GuestProof
from . import checkout,pricing
from .models import Order


class Choice(Person):
    rate=forms.TypedChoiceField(label="Тариф",coerce=int)


class Code(forms.Form):
    code=forms.SlugField(label="Промокод, если есть",required=False,max_length=32)


def offers(policy):
    now=timezone.now()
    rows=list(policy.rates.filter(enabled=True,starts__lte=now,ends__gt=now))
    for row in rows:
        row.early=row.early_start is not None and row.early_start<=now<row.early_end
        row.label=pricing.rubles(row.early_amount if row.early else row.amount)
    return rows


@gated
@sensitive_post_parameters()
@require_http_methods(["GET","POST"])
def select(request,pk):
    pricing.guard()
    client=browser(request)
    proof=get_object_or_404(GuestProof.objects.select_related("admission__occurrence__event"),pk=pk,
        owner_digest=owner(client),verified_at__isnull=False,expires_at__gt=timezone.now(),
        admission__occurrence__event__registration_mode="paid",admission__occurrence__event__status="published")
    check_owner(proof,request.user)
    if proof.used_at:
        return redirect("order",pk=get_object_or_404(Order,operation=pk).pk)
    rates=offers(proof.admission)
    post=request.POST if request.method=="POST" else None
    editing=post if post is not None and "quote" not in post else None
    initial=participant_defaults(request,proof.quantity)
    if initial is not None:
        editing=post=None
    people=[Choice(editing,prefix=f"person-{i}",initial=initial[i] if initial else None)
            for i in range(proof.quantity)]
    for person in people:
        person.fields["rate"].choices=[(row.pk,f"{row.title} · {row.label}") for row in rates]
    promo=Code(editing,initial={"code":request.POST.get("code","")} if initial else None)
    context=dict(member=request.user.is_authenticated,people=people,rates=rates,proof=proof,promo=promo,terms=checkout.TERMS)
    try:
        if post is not None and "quote" in post:
            order=checkout.place(pk,client,post["quote"],post.get("consent"),account=request.user)
            return redirect("order",pk=order.pk)
        if editing is not None and promo.is_valid() and all(person.is_valid() for person in people):
            rows=[person.cleaned_data for person in people]
            lines,quote=checkout.review(pk,client,rows,promo.cleaned_data["code"],account=request.user)
            for line,person in zip(lines,rows):
                line.update(person=person,amount=pricing.rubles(line["total"]),saving=pricing.rubles(line["discount"]))
            from apps.registration.repeats import possible_duplicate
            context["duplicate"] = possible_duplicate(proof, rows, client, request.user, accessible_orders(request))
            context.update(lines=lines,quote=quote,total=pricing.rubles(sum(x["total"] for x in lines)))
    except ValidationError as error:
        context["errors"]=error.messages
    return render(request,"billing/select.html",context,status=400 if post is not None and "quote" not in context else 200)


def accessible_orders(request):
    digest=owner(browser(request))
    now=timezone.now()
    renewed=Order.objects.filter(orderaccess__recovery__owner_digest=digest,
        orderaccess__recovery__verified_at__isnull=False,orderaccess__recovery__expires_at__gt=now)
    scope=Q(owner_digest=digest,access_until__gt=now)|Q(pk__in=renewed)
    if request.user.is_authenticated:
        scope |= Q(account=request.user,account__is_active=True,account__auth_version=request.user.auth_version)
    return Order.objects.filter(scope)


@gated
@require_GET
def order(request,pk):
    pricing.guard()
    item=get_object_or_404(accessible_orders(request).select_related("admission__occurrence__event"),pk=pk)
    return render(request,"billing/order.html",dict(item=item,total=pricing.rubles(item.amount)))
