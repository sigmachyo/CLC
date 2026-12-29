"""One bounded read of settlement exceptions under the same lock as settlement."""
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q, Subquery, F
from django.http import Http404
from django.utils import timezone

from apps.registration.models import Admission
from .ledger import summary
from .settlement import can_recheck
from .models import PaymentCheck, ExternalCorrection, PaymentRead, Order, OrderLine
from .pricing import rubles


STATES = {"pending":"Ожидание","confirmed":"Подтверждён","failed":"Отказ","review":"Проверка"}
FILTERS = {"attention":"Требуют проверки", **STATES}
RESULTS = {
    "pending":"Ожидание ответа", "success":"Поступление подтверждено", "failed":"Отказ",
    "unknown":"Статус неизвестен", "mismatch":"Данные не совпали",
    "conflict":"Противоречивый результат", "review":"Выдача требует проверки",
}


def exceptions(order, now):
    reasons = []
    if order.conflict:
        reasons.append("Обнаружено противоречие в результатах сверки")
    if order.correction_issue:
        reasons.append("Есть непринятая внешняя корректировка.")
    if order.received is not None and not order.booking_id:
        reasons.append("Поступление учтено, билеты не выданы. Проверьте проведение и условия заказа.")
    if order.state=="review" and order.latest=="mismatch":
        reasons.append("Не совпали данные операции. Сверьте номер, сумму, валюту и получателя.")
    if order.state=="pending" and order.review_at<=now:
        reasons.append("Срок ожидания истёк. Нужна проверка статуса.")
    if order.state=="review" and not reasons:
        reasons.append("Результат не определён. Дождитесь сверки перед повторным оформлением.")
    return reasons


def flagged_rows(rows):
    checks = PaymentCheck.objects.filter(attempt__order_id=OuterRef("pk"),result="conflict")
    rejected = ExternalCorrection.objects.filter(receipt__attempt__order_id=OuterRef("pk"),accepted=False)
    return rows.annotate(
        conflict=Exists(checks), correction_issue=Exists(rejected), received=F("attempt__receipt__amount"),
    )


def attention(now):
    return (Q(state="review") | Q(state="pending",review_at__lte=now) |
            Q(conflict=True) | Q(correction_issue=True) | Q(received__isnull=False,booking=None))


def mark_page(page, grants, now):
    # Only the current page and only events on which this staff member can read payments.
    allowed=grants.filter(capability="finance.view")
    if not allowed.filter(scope_type="global").exists():
        ids=set(allowed.filter(scope_type="event",event_id__in=[r.occurrence.event_id for r in page]).values_list("event_id",flat=True))
        keys=[row.pk for row in page if row.occurrence.event_id in ids]
    else:
        keys=[row.pk for row in page]
    rows=Order.objects.filter(admission_id__in=keys,amount__gt=0)
    flagged=set(flagged_rows(rows).filter(attention(now)).values_list("admission_id",flat=True).distinct())
    for item in page:
        item.attention=item.pk in flagged


@transaction.atomic
def report(policy, key, selected, number):
    from apps.accounts.editorial import editor
    from .pricing import guard
    guard()
    session, _ = editor(key, ["finance.view"],event_id=policy.occurrence.event_id,write=True)
    actor = session.staff.account.public_id
    if selected and selected not in FILTERS:
        raise Http404
    Admission.objects.select_for_update().get(pk=policy.pk)
    now = timezone.now()
    recent = PaymentCheck.objects.filter(attempt__order_id=OuterRef("pk")).order_by("-checked_at","-pk")
    lines = OrderLine.objects.filter(order_id=OuterRef("pk")).values("order_id").annotate(n=Count("pk"))
    rows = flagged_rows(policy.orders.filter(amount__gt=0)).defer("participants","email","owner_digest").annotate(
        size=Subquery(lines.values("n")[:1]), attempt_ref=F("attempt__id"),
        last_manual=Subquery(recent.filter(requested_by__isnull=False).values("checked_at")[:1]),
        latest=Subquery(recent.values("result")[:1]),last_check=Subquery(recent.values("checked_at")[:1]))
    if selected=="attention":
        rows=rows.filter(attention(now))
    elif selected:
        rows=rows.filter(state=selected)
    page=Paginator(rows.order_by("-created_at","pk"),25).get_page(number)
    for item in page:
        item.label=rubles(item.amount)
        item.status=STATES[item.state]
        item.retry=bool(item.attempt_ref and can_recheck(item.state,item.review_at,item.last_manual,now))
        item.issues=exceptions(item,now)
        item.check_label=RESULTS.get(item.latest,"Проверок пока нет")
        item.receipt_label=rubles(item.received) if item.received is not None else None
    totals=summary(policy)
    PaymentRead.objects.create(actor=actor,admission=policy,selection=selected or "all",
                               shown=len(page.object_list))
    return dict(page=page,states=FILTERS,selected=selected,totals=totals)
