"""Reprice under the admission lock and commit a single group operation without provider I/O."""
from collections import Counter
from datetime import timedelta

from django.core import signing
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.registration.models import Booking,Admission,Registration,RegistrationAudit,GuestProof
from apps.registration.account_checkout import check_owner
from apps.registration.services import owner,meeting_lock,active_count
from apps.registration.tickets import issue
from .models import Order,OrderLine,Attempt,OrderAudit
from .pricing import guard,price

TERMS="sandbox-finance-v1"


def counted(policy):
    return OrderLine.objects.filter(order__admission=policy).filter(Q(order__state__in=["pending","review"]) |
        Q(order__state="confirmed",registration__isnull=False,registration__cancelled_at=None))


def reserved_count(policy):
    return OrderLine.objects.filter(order__admission=policy,order__reserved=True).count()


def validate(policy,proof,people):
    row=policy.occurrence
    now=timezone.now()
    if (row.event.registration_mode!="paid" or row.event.status!="published" or row.schedule_state!="scheduled"
        or not policy.ticketed or not policy.named or not policy.enabled or not policy.opens_at<=now<policy.closes_at
        or proof.generation!=policy.generation or proof.occurrence_revision!=row.revision or not proof.verified_at
        or proof.expires_at<=now or proof.used_at or len(people)!=proof.quantity):
        raise ValidationError("Изменились условия или истекло подтверждение.")
    for person in people:
        for field in ("first_name","last_name"):
            if not person[field].strip() or len(person[field])>80:
                raise ValidationError("Проверьте имя и фамилию участника.")


def capacity(policy,lines):
    limited=policy.capacity is not None
    if limited and active_count(policy)+reserved_count(policy)+len(lines)>policy.capacity:
        raise ValidationError("Недостаточно мест.")
    used=counted(policy)
    for field,items in (("rate",policy.rates),("promo",policy.promotions)):
        requested=Counter(x[field] for x in lines if x[field])
        for item in items.filter(pk__in=requested,quota__isnull=False):
            limited=True
            query={"rate_id" if field=="rate" else "promotion_id":item.pk}
            if used.filter(**query).count()+requested[item.pk]>item.quota:
                raise ValidationError("Недостаточно мест по тарифу или исчерпан лимит скидки.")
    return limited


def review(pk,browser,people,code,*,account=None):
    guard()
    proof=GuestProof.objects.select_related("admission__occurrence__event").filter(pk=pk,
        owner_digest=owner(browser)).first()
    if not proof:
        raise PermissionDenied
    check_owner(proof,account)
    validate(proof.admission,proof,people)
    lines=price(proof.admission,[x["rate"] for x in people],code)
    capacity(proof.admission,lines)
    token=signing.dumps([people,code,lines,TERMS],salt=f"checkout.{pk}.{proof.owner_digest}",compress=True)
    return lines,token


def _fulfill(order,policy):
    if order.booking_id:
        return order.booking
    if order.state not in ("pending","review") or (order.amount and order.attempt.state!="success"):
        raise ValidationError("Оплата не подтверждена.")
    lines=list(order.lines.all())
    if not lines or len(lines)!=len(order.participants) or sum(x.total for x in lines)!=order.amount:
        raise ValidationError("Проверьте позиции заказа.")
    booking=Booking.objects.create(operation=order.operation,admission=policy,email=order.email,
        verified_at=order.verified_at,owner_digest=order.owner_digest,access_until=order.access_until,
        terms_version=order.terms_version)
    from apps.registration.models import BookingAccess
    grants=order.orderaccess_set.filter(recovery__verified_at__isnull=False,
        recovery__expires_at__gt=timezone.now())
    BookingAccess.objects.bulk_create([BookingAccess(booking=booking,recovery_id=key)
        for key in grants.values_list("recovery_id",flat=True)])
    rows=Registration.objects.bulk_create([Registration(booking=booking,position=i,first_name=person["first_name"],
        last_name=person["last_name"]) for i,person in enumerate(order.participants,1)])
    for line,person in zip(lines,rows):
        line.registration=person
    OrderLine.objects.bulk_update(lines,["registration"])
    issue(rows)
    RegistrationAudit.objects.create(admission=policy,generation=policy.generation,action="confirm",booking=booking)
    order.state="confirmed"
    order.reserved=False
    order.booking=booking
    order.email=""
    order.participants=[]
    order.save()
    OrderAudit.objects.create(order=order,action="confirm")
    from .notifications import enqueue as notify
    notify(order)
    return booking


@transaction.atomic
def place(pk,browser,token,consent,*,account=None):
    guard()
    digest=owner(browser)
    if consent!=TERMS:
        raise ValidationError("Подтвердите условия тестовой операции.")
    initial=GuestProof.objects.select_related("admission__occurrence").filter(pk=pk,owner_digest=digest).first()
    if not initial:
        raise PermissionDenied
    check_owner(initial,account,lock=True)
    meeting=meeting_lock(initial.admission.occurrence)
    policy=Admission.objects.select_for_update().get(pk=initial.admission_id)
    policy.occurrence=meeting
    proof=GuestProof.objects.select_for_update().filter(pk=pk,owner_digest=digest).first()
    if not proof:
        raise ValidationError("Повторите подтверждение почты.")
    if proof.used_at:
        return Order.objects.get(operation=pk,owner_digest=digest)
    try:
        people,code,previous,terms=signing.loads(token,salt=f"checkout.{pk}.{digest}",max_age=300)
    except signing.BadSignature:
        raise ValidationError("Проверьте расчёт повторно.")
    validate(policy,proof,people)
    lines=price(policy,[x["rate"] for x in people],code)
    if lines!=previous or terms!=TERMS:
        raise ValidationError("Цена или условия изменились. Подтвердите новый расчёт.")
    limited=capacity(policy,lines)
    now=timezone.now()
    amount=sum(x["total"] for x in lines)
    order=Order.objects.create(account_id=proof.account_id,operation=pk,admission=policy,generation=policy.generation,
        occurrence_revision=meeting.revision,owner_digest=digest,email=proof.email,verified_at=proof.verified_at,
        participants=[{"first_name":x["first_name"],"last_name":x["last_name"]} for x in people],
        amount=amount,reserved=bool(amount and limited),review_at=now+timedelta(minutes=15),
        access_until=now if proof.account_id else now+timedelta(minutes=30),terms_version=TERMS)
    OrderLine.objects.bulk_create([OrderLine(order=order,position=i,rate_id=x["rate"],promotion_id=x["promo"],
        title=x["title"],terms=x["terms"],rate_version=x["version"],promo_version=x["promo_version"],
        early=x["early"],base=x["base"],discount=x["discount"],total=x["total"]) for i,x in enumerate(lines,1)])
    OrderAudit.objects.create(order=order,action="create")
    proof.email=""
    proof.used_at=now
    proof.save()
    if amount:
        from .polling import enqueue
        enqueue(Attempt.objects.create(order=order,amount=amount))
    else:
        _fulfill(order,policy)
    return order
