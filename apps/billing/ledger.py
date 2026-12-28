"""Accounting for local fixtures only. No payment or refund initiation."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.editorial import editor
from .models import ReceiptFact,ExternalCorrection,SandboxStatement
from .pricing import guard,rubles


def total(rows):
    return rows.aggregate(value=Sum("amount",default=0))["value"]


@transaction.atomic
def reconcile(key,policy,document):
    guard()
    session,_=editor(key,["finance.reconcile"],event_id=policy.occurrence.event_id,write=True)
    from apps.registration.models import Admission
    Admission.objects.select_for_update().get(pk=policy.pk)
    source=SandboxStatement.objects.select_for_update().filter(pk=document).first()
    if not source:
        raise ValidationError("Документ не сопоставлен.")
    receipt=ReceiptFact.objects.select_for_update(of=("self",)).filter(
        attempt__external_id=source.external_id,attempt__order__admission=policy).first()
    if not receipt:
        raise ValidationError("Документ не сопоставлен.")
    existing=ExternalCorrection.objects.filter(pk=document).first()
    if existing:
        if (existing.receipt_id,existing.amount,existing.occurred_at)!=(receipt.pk,source.amount,source.occurred_at):
            raise ValidationError("Ранее учтённый документ изменился.")
        return existing
    used=total(ExternalCorrection.objects.filter(receipt=receipt,accepted=True))
    accepted=(receipt.received_at<=source.occurred_at<=timezone.now() and used+source.amount<=receipt.amount)
    return ExternalCorrection.objects.create(document=document,receipt=receipt,amount=source.amount,
        occurred_at=source.occurred_at,actor=session.staff,accepted=accepted)


@transaction.atomic
def summary(policy):
    from apps.registration.models import Admission
    Admission.objects.select_for_update().get(pk=policy.pk)
    receipts=ReceiptFact.objects.filter(attempt__order__admission=policy)
    changes=ExternalCorrection.objects.filter(receipt__attempt__order__admission=policy)
    gross=total(receipts)
    returned=total(changes.filter(accepted=True))
    sales=policy.orders.filter(state="confirmed",amount__gt=0)
    return dict(gross=rubles(gross),returned=rubles(returned),net=rubles(gross-returned),
        sales=rubles(total(sales)),number=sales.count(),exceptions=changes.filter(accepted=False).count())
