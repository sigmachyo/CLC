"""Isolated simulation. No outbound traffic and no public payment mutation."""
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.registration.models import Admission
from apps.registration.services import meeting_lock,active_count
from .checkout import _fulfill,reserved_count
from .models import Order,Attempt,OrderAudit,SandboxSnapshot,PaymentCheck
from .pricing import guard


def simulate(pk,status):
    guard()
    attempt=Attempt.objects.get(pk=pk)
    SandboxSnapshot.objects.update_or_create(external_id=attempt.external_id,defaults=dict(
        reference=attempt.order_id,merchant="kclc-local",currency="RUB",
        amount=attempt.amount+int(status=="mismatch"),status="success" if status=="mismatch" else status))


@transaction.atomic
def check(pk,signal=None):
    guard()
    signal=signal or uuid4()
    initial=Attempt.objects.select_related("order__admission__occurrence").get(pk=pk)
    row=meeting_lock(initial.order.admission.occurrence)
    policy=Admission.objects.select_for_update().get(pk=initial.order.admission_id)
    order=Order.objects.select_for_update().get(pk=initial.order_id)
    attempt=Attempt.objects.select_for_update().get(pk=pk)
    previous=PaymentCheck.objects.filter(pk=signal).first()
    if previous:
        if previous.attempt_id!=pk:
            raise ValidationError("Идентификатор уже использован.")
        return previous.result
    remote=SandboxSnapshot.objects.select_for_update().filter(pk=attempt.external_id).first()
    result=remote.status if remote else "unknown"
    if remote and (remote.reference!=order.pk or remote.currency!=order.currency or remote.merchant!=attempt.merchant
                   or remote.amount!=order.amount or attempt.amount!=order.amount):
        result="mismatch"

    def milestone(action):
        OrderAudit.objects.get_or_create(order=order,action=action)

    if result=="success":
        from .models import ReceiptFact
        ReceiptFact.objects.get_or_create(attempt=attempt,defaults={"received_at":timezone.now(),"amount":remote.amount})
    if attempt.state in ("success","failed") and result!=attempt.state:
        milestone("mismatch")
        result="conflict"
    elif order.state not in ("confirmed","failed"):
        attempt.state="unknown" if result=="mismatch" else result
        attempt.save(update_fields=["state"])
        order.attempt=attempt
        if result=="failed":
            order.state="failed"
            order.reserved=False
            order.email=""
            order.participants=[]
            milestone("fail")
        elif result=="success":
            if (policy.enabled and policy.ticketed and policy.named and policy.generation==order.generation
                and row.revision==order.occurrence_revision and row.schedule_state=="scheduled"
                and row.event.registration_mode=="paid" and row.event.status=="published"
                and row.effective_end_at and row.effective_end_at>timezone.now()
                and (policy.capacity is None or (order.reserved and
                    active_count(policy)+reserved_count(policy)<=policy.capacity))):
                _fulfill(order,policy)
            else:
                result="review"
        if result in ("unknown","mismatch","review") or (result=="pending" and timezone.now()>=order.review_at):
            order.state="review"
            milestone("review")
            if result!="pending":
                milestone(result)
        order.save()
    PaymentCheck.objects.create(signal=signal,attempt=attempt,result=result)
    return result
