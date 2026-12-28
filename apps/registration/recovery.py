"""Re-establish time-limited access to guest operations via a separate email challenge."""
from datetime import timedelta
import hmac
import secrets

from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.verification import _digest, _take_bucket, normalize_email
from .models import Booking, Recovery, BookingAccess
from .services import guard, owner


def owned(browser):
    guard()
    now=timezone.now()
    digest=owner(browser)
    claims=BookingAccess.objects.filter(recovery__owner_digest=digest,recovery__verified_at__isnull=False,
                                        recovery__expires_at__gt=now)
    return Booking.objects.filter(Q(owner_digest=digest,access_until__gt=now)|Q(pk__in=claims.values("booking_id")))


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
    code=f"{secrets.randbelow(100000000):08d}"
    item=Recovery(email=email,owner_digest=digest,operation=operation,expires_at=now+timedelta(minutes=10))
    item.verifier=_digest("guest-recovery",item.pk,digest,code)
    item.save()
    transaction.on_commit(lambda: send_mail("Поиск тестовых билетов",f"Код подтверждения почты {code}",
                                            "sandbox@example.invalid",[email]))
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
    rows=Booking.objects.filter(email=item.email,created_at__lte=now)
    if item.operation:
        rows=rows.filter(pk=item.operation)
    BookingAccess.objects.bulk_create([BookingAccess(booking_id=key,recovery=item)
        for key in rows.order_by("-created_at","pk").values_list("pk",flat=True)[:50]])
    item.email=item.verifier=""
    item.verified_at=now
    item.expires_at=now+timedelta(minutes=30)
    item.save()
    return True
