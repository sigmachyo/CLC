"""Re-establish time-limited access to guest operations via a separate email challenge."""
from datetime import timedelta
import hmac
import secrets

from django.conf import settings
from django.core.exceptions import ValidationError
from apps.core.otp import queue
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.verification import _digest, _take_bucket, normalize_email
from apps.events.models import Event, EventOccurrence
from .models import Booking, Recovery, BookingAccess
from .services import guard, owner


def account_scope(account):
    scope = Q(accountbooking__account_id=account.pk,accountbooking__account__is_active=True,
              accountbooking__account__auth_version=account.auth_version)
    if settings.ENABLE_FINANCE_SANDBOX:
        scope |= Q(purchase__account_id=account.pk,purchase__account__is_active=True,
                   purchase__account__auth_version=account.auth_version)
    return scope


def next_account_booking(account):
    return (
        Booking.objects.filter(
            account_scope(account),
            admission__occurrence__event__status=Event.Status.PUBLISHED,
            admission__occurrence__schedule_state=EventOccurrence.State.SCHEDULED,
            admission__occurrence__effective_start_at__gte=timezone.now(),
            participants__isnull=False,
            participants__cancelled_at__isnull=True,
        )
        .select_related("admission__occurrence__event")
        .order_by("admission__occurrence__effective_start_at", "pk")
        .distinct()
        .first()
    )


def owned(browser,account=None):
    guard()
    now=timezone.now()
    digest=owner(browser)
    claims=BookingAccess.objects.filter(recovery__owner_digest=digest,recovery__verified_at__isnull=False,
                                        recovery__expires_at__gt=now)
    scope=Q(owner_digest=digest,access_until__gt=now)|Q(pk__in=claims.values("booking_id"))
    if account and account.is_authenticated:
        scope |= account_scope(account)
    return Booking.objects.filter(scope)


@transaction.atomic
def start(browser,email,operation=None):
    guard()
    email=normalize_email(email)
    if not email.endswith("@example.invalid"):
        raise ValidationError("Для теста используйте адрес в домене example.invalid.")
    now=timezone.now()
    digest=owner(browser)
    for scope,limit,seconds in (("global",60,60),("email:"+email,5,3600),("browser:"+digest,1,60)):
        if not _take_bucket(_digest("recovery-rate",scope),now,limit,timedelta(seconds=seconds)):
            return None
    Recovery.objects.filter(owner_digest=digest,verified_at=None).update(expires_at=now,verifier="",email="")
    code=f"{secrets.randbelow(100000000):08d}"
    item=Recovery(email=email,owner_digest=digest,operation=operation,expires_at=now+timedelta(minutes=10))
    item.verifier=_digest("guest-recovery",item.pk,digest,code)
    item.save()
    queue(item, code)
    return item.pk


@transaction.atomic
def verify(pk,browser,code):
    guard()
    now=timezone.now()
    item=Recovery.objects.select_for_update().filter(pk=pk,owner_digest=owner(browser),failures__lt=5,
                                                     verified_at=None,expires_at__gt=now).first()
    if not item:
        return False
    if not hmac.compare_digest(item.verifier,_digest("guest-recovery",pk,item.owner_digest,code)):
        item.failures+=1
        if item.failures==5:
            item.email=item.verifier=""
        item.save()
        return False
    # Lock pending purchases before looking up bookings. A concurrent settlement
    # either inherits this grant or commits its booking before the next query.
    if settings.ENABLE_FINANCE_SANDBOX:
        from apps.billing.models import Order, OrderAccess
        orders=Order.objects.select_for_update().filter(
            email=item.email,state__in=["pending","review"],created_at__lte=now)
        if item.operation:
            orders=orders.filter(pk=item.operation)
        keys=list(orders.order_by("-created_at","pk").values_list("pk",flat=True)[:50])
        OrderAccess.objects.bulk_create([OrderAccess(order_id=key,recovery=item) for key in keys])
    rows=Booking.objects.filter(email=item.email,created_at__lte=timezone.now())
    if item.operation:
        match=Q(pk=item.operation)
        if settings.ENABLE_FINANCE_SANDBOX:
            match |= Q(purchase__pk=item.operation)
        rows=rows.filter(match)
    BookingAccess.objects.bulk_create([BookingAccess(booking_id=key,recovery=item)
        for key in rows.order_by("-created_at","pk").values_list("pk",flat=True)[:50]])
    item.email=item.verifier=""
    item.verified_at=now
    item.expires_at=now+timedelta(minutes=30)
    item.save()
    return True


@transaction.atomic
def link(account,browser,booking_id,challenge):
    from django.core.exceptions import PermissionDenied
    from apps.accounts.models import Account
    from .models import AccountBooking

    guard()
    if not account.is_authenticated:
        raise PermissionDenied
    actor=Account.objects.select_for_update().filter(pk=account.pk,is_active=True,
        auth_version=account.auth_version).first()
    if not actor:
        raise PermissionDenied
    proof=Recovery.objects.select_for_update().filter(pk=challenge,owner_digest=owner(browser),
        verified_at__isnull=False).first()
    if not proof:
        raise PermissionDenied
    booking=Booking.objects.select_for_update(of=("self",)).filter(pk=booking_id,
        bookingaccess__recovery=proof,verified_at__isnull=False,channel="remote").first()
    if not booking or not actor.emails.filter(email=booking.email,verified_at__isnull=False).exists():
        raise PermissionDenied
    now=timezone.now()
    if proof.expires_at<=now:
        raise PermissionDenied
    if hasattr(booking,"purchase") and booking.purchase.account_id not in (None,actor.pk):
        raise PermissionDenied
    record,_=AccountBooking.objects.get_or_create(booking=booking,defaults={
        "account":actor,"verified_at":proof.verified_at,"linked_at":now})
    if record.account_id!=actor.pk:
        raise PermissionDenied
    return record
