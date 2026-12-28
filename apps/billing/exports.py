"""Single occurrence, local dates, aggregate only. No filesystem or external URLs."""
import csv
import json
from datetime import date,datetime,time,timedelta
from io import StringIO
from uuid import uuid4

from django import forms
from django.core import signing
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction
from django.utils import timezone
from webauthn import options_to_json
from webauthn.helpers.exceptions import WebAuthnException

from apps.accounts.editorial import editor
from apps.accounts.models import StaffPasskey
from apps.accounts.passkeys import assertion_options,verify_assertion
from apps.accounts.policy import valid_session
from apps.registration.models import Admission
from .ledger import total
from .models import ExportAudit,ReceiptFact,ExternalCorrection,OrderAudit,PaymentCheck
from .pricing import guard


class Period(forms.Form):
    first=forms.DateField(label="С даты",widget=forms.DateInput(attrs={"type":"date"},format="%Y-%m-%d"))
    last=forms.DateField(label="По дату включительно",widget=forms.DateInput(attrs={"type":"date"},format="%Y-%m-%d"))

    def clean(self):
        values=super().clean()
        if "first" in values and "last" in values:
            first,last=values["first"],values["last"]
            if first<date(2000,1,1) or last>timezone.localdate() or not 0<=(last-first).days<366:
                raise ValidationError("Выберите до 366 дней с 2000 года по сегодня.")
        return values


def authorize(key,policy,write=False):
    guard()
    session=valid_session(key,timezone.now(),high_risk=True)
    if not session or session.method!="webauthn":
        raise PermissionDenied
    session,grants=editor(key,["finance.export"],event_id=policy.occurrence.event_id,write=write)
    if session.method!="webauthn":
        raise PermissionDenied
    return session,grants["finance.export"]


def review(key,policy,first,last):
    session,grant=authorize(key,policy)
    options=assertion_options(session.staff)
    if not options:
        raise PermissionDenied
    data=dict(operation=str(uuid4()),policy=policy.pk,event=policy.occurrence.event_id,
        grant=grant.pk,revision=grant.revision,first=first.isoformat(),last=last.isoformat(),
        challenge=options.challenge.hex())
    return dict(token=signing.dumps(data,salt=f"finance.export.{key}"),
        options=json.loads(options_to_json(options)),first=first,last=last)


def report(policy,first,last):
    start=timezone.make_aware(datetime.combine(first,time.min))
    end=timezone.make_aware(datetime.combine(last+timedelta(days=1),time.min))
    receipts=ReceiptFact.objects.filter(attempt__order__admission=policy,received_at__gte=start,received_at__lt=end)
    changes=ExternalCorrection.objects.filter(receipt__attempt__order__admission=policy,
        occurred_at__gte=start,occurred_at__lt=end)
    conflicts=PaymentCheck.objects.filter(attempt__order__admission=policy,checked_at__gte=start,
        checked_at__lt=end,result__in=["conflict","mismatch","unknown","review"])
    confirmations=OrderAudit.objects.filter(action="confirm",created_at__gte=start,created_at__lt=end)
    sales=policy.orders.filter(pk__in=confirmations.values("order_id"),amount__gt=0)
    gross=total(receipts)
    returned=total(changes.filter(accepted=True))
    output=StringIO()
    writer=csv.writer(output,delimiter=";")
    writer.writerow(["Встреча","Канал","С","По включительно","Часовой пояс","Сформировано",
        "Заказы","Стоимость коп.","Поступления коп.","Корректировки коп.","Остаток коп.",
        "Комиссии","Зачисления","Отклонённые корректировки","Попытки с отклонениями при проверке"])
    writer.writerow([str(policy.occurrence.public_id),"sandbox",first,last,timezone.get_current_timezone_name(),
        timezone.localtime().isoformat(),sales.count(),total(sales),gross,returned,gross-returned,
        "нет подтверждённых данных","нет подтверждённых данных",changes.filter(accepted=False).count(),
        conflicts.values("attempt_id").distinct().count()])
    return output.getvalue().encode("utf-8-sig")


@transaction.atomic
def confirm(key,policy,token,credential):
    try:
        data=signing.loads(token,salt=f"finance.export.{key}",max_age=90)
    except signing.BadSignature:
        raise ValidationError("Подтверждение устарело.")
    session,grant=authorize(key,policy,write=True)
    if (data["grant"]!=grant.pk or data["revision"]!=grant.revision or data["policy"]!=policy.pk
        or data["event"]!=policy.occurrence.event_id or ExportAudit.objects.filter(pk=data["operation"]).exists()):
        raise PermissionDenied
    try:
        if not credential or len(credential)>32768:
            raise ValueError
        verify_assertion(session.staff.account,session.staff,credential,bytes.fromhex(data["challenge"]))
    except (WebAuthnException,ValueError,TypeError,KeyError,IndexError,AttributeError,StaffPasskey.DoesNotExist):
        raise ValidationError("Проверка ключа не пройдена.")
    Admission.objects.select_for_update().get(pk=policy.pk)
    first,last=date.fromisoformat(data["first"]),date.fromisoformat(data["last"])
    payload=report(policy,first,last)
    ExportAudit.objects.create(operation=data["operation"],actor=session.staff,admission=policy,first=first,last=last)
    return payload
