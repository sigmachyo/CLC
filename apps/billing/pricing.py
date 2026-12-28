"""One authoritative integer RUB calculation per participant."""
from datetime import datetime
from decimal import Decimal

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import IntegrityError,transaction
from django.utils import timezone

from apps.accounts.editorial import editor
from apps.registration.models import Admission
from apps.registration.services import guard as registration_guard,meeting_lock
from .models import Rate,Promotion,PricingAudit


def guard():
    registration_guard()
    if not settings.ENABLE_FINANCE_SANDBOX:
        raise PermissionDenied


def rubles(value):
    return f"{value//100},{value%100:02d} ₽"


def money(label,required=True):
    return forms.DecimalField(label=label,min_value=Decimal(0),max_value=Decimal("10000000"),
        decimal_places=2,max_digits=10,required=required,widget=forms.NumberInput(attrs={"step":"0.01"}))


def date_widget():
    return forms.DateTimeInput(format="%Y-%m-%dT%H:%M",attrs={"type":"datetime-local"})


class PriceForm(forms.ModelForm):
    revision=forms.IntegerField(min_value=0,max_value=2**31-1,widget=forms.HiddenInput)
    confirm=forms.BooleanField(label="Подтверждаю условия для новых оформлений")

    def __init__(self,*args,policy,**kwargs):
        super().__init__(*args,**kwargs)
        self.policy=policy
        self.initial["revision"]=self.instance.version if self.instance.pk else 0
        if not self.instance.pk:
            self.initial.update(starts=policy.opens_at,ends=policy.closes_at)
        for key in ("amount","early_amount","discount"):
            if key in self.fields and self.initial.get(key) is not None:
                self.initial[key]=Decimal(self.initial[key])/100
        if "rates" in self.fields:
            self.fields["rates"].queryset=policy.rates.all()

    def clean(self):
        data=super().clean()
        for key in ("amount","early_amount","discount"):
            if data.get(key) is not None:
                data[key]=int(data[key]*100)
        if data.get("code"):
            data["code"]=data["code"].upper()
        if data.get("starts") and data.get("ends") and not self.policy.opens_at.replace(
                second=0,microsecond=0)<=data["starts"]<data["ends"]<=self.policy.closes_at:
            raise ValidationError("Проверьте границы периода регистрации.")
        return data


class RateForm(PriceForm):
    amount=money("Цена в рублях")
    early_amount=money("Ранняя цена в рублях",False)

    class Meta:
        model=Rate
        fields=("title","terms","amount","quota","position","starts","ends","early_amount","early_start","early_end","enabled")
        labels=dict(title="Тариф",terms="Условия категории",quota="Лимит билетов",position="Порядок",
                    starts="Начало",ends="Окончание",early_start="Начало ранней цены",
                    early_end="Окончание ранней цены",enabled="Доступен")
        widgets={key:date_widget() for key in ("starts","ends","early_start","early_end")}


class PromotionForm(PriceForm):
    discount=money("Скидка в рублях за билет",False)

    class Meta:
        model=Promotion
        fields=("code","rates","starts","ends","percent","discount","quota","enabled")
        labels=dict(code="Промокод",rates="Разрешённые тарифы",starts="Начало",ends="Окончание",
                    percent="Скидка в процентах",quota="Лимит билетов",enabled="Доступен")
        widgets={"starts":date_widget(),"ends":date_widget(),"rates":forms.CheckboxSelectMultiple()}


FORMS={"rate":RateForm,"promo":PromotionForm}


def snapshot(item):
    if not item.pk:
        return {}
    values={}
    for key in FORMS["rate" if isinstance(item,Rate) else "promo"].Meta.fields:
        value=getattr(item,key)
        if key=="rates":
            value=list(value.order_by("pk").values_list("pk",flat=True))
        values[key]=value.isoformat() if isinstance(value,datetime) else value
    return values


@transaction.atomic
def update(key,admission,kind,pk,data):
    guard()
    if kind not in FORMS:
        raise ValidationError("Неизвестный тип цены.")
    session,_=editor(key,["pricing.manage"],write=True,event_id=admission.occurrence.event_id)
    row=meeting_lock(admission.occurrence)
    if row.event.registration_mode!="paid" or row.schedule_state!="scheduled" or row.event.status!="published":
        raise ValidationError("Доступно только для активного платного события.")
    policy=Admission.objects.select_for_update().get(occurrence=row)
    model=FORMS[kind].Meta.model
    item=model.objects.select_for_update().filter(admission=policy,pk=pk).first() if pk else model(admission=policy)
    if not item:
        raise PermissionDenied
    before=snapshot(item)
    previous=item.version if pk else 0
    form=FORMS[kind](data,policy=policy,instance=item)
    if not form.is_valid() or form.cleaned_data["revision"]!=previous:
        raise ValidationError("Проверьте значения и текущую версию.")
    if pk and item.quota is not None:
        from .checkout import counted
        field="rate_id" if kind=="rate" else "promotion_id"
        if counted(policy).filter(**{field:item.pk}).count()>item.quota:
            raise ValidationError("Квота ниже числа уже оформленных и ожидающих билетов.")
    item.version=previous+1
    try:
        form.save()
    except IntegrityError:
        raise ValidationError("Такое название или код уже есть.")
    PricingAudit.objects.create(actor=session.staff.account.public_id,version=item.version,before=before,
        after=snapshot(item),rate=item if kind=="rate" else None,promotion=item if kind=="promo" else None)
    return item


def price(policy,ids,code="",now=None):
    guard()
    now=now or timezone.now()
    if not 1<=len(ids)<=policy.per_booking:
        raise ValidationError("Проверьте количество билетов.")
    rates={x.pk:x for x in policy.rates.filter(enabled=True,starts__lte=now,ends__gt=now,pk__in=ids)}
    if set(ids)!=rates.keys():
        raise ValidationError("Тариф недоступен.")
    promo=None
    eligible=set()
    if code.strip():
        promo=policy.promotions.filter(enabled=True,starts__lte=now,ends__gt=now,code=code.strip().upper()).first()
        if not promo:
            raise ValidationError("Промокод недоступен.")
        eligible=set(promo.rates.values_list("pk",flat=True))
    lines=[]
    for pk in ids:
        rate=rates[pk]
        early=rate.early_start is not None and rate.early_start<=now<rate.early_end
        base=rate.early_amount if early else rate.amount
        applies=pk in eligible and not early and base>0
        discount=0
        if applies:
            discount=min(base,promo.discount) if promo.discount else (base*promo.percent+50)//100
        lines.append(dict(rate=pk,version=rate.version,title=rate.title,terms=rate.terms,early=early,base=base,
            promo=promo.pk if applies else None,promo_version=promo.version if applies else None,
            discount=discount,total=base-discount))
    if promo and not any(x["discount"] for x in lines):
        raise ValidationError("Промокод не подходит. Ранняя цена не суммируется со скидкой.")
    return lines
