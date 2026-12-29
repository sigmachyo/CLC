"""Loopback-only test protocol. No production PSP endpoint or network I/O."""
import json
from datetime import timedelta
from secrets import compare_digest
from uuid import UUID,uuid4

from django.conf import settings
from django.db import DatabaseError,transaction
from django.http import Http404,HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.core.models import Job
from .models import Attempt,PaymentSignal
from .pricing import guard
from .settlement import check


def unique_fields(pairs):
    data=dict(pairs)
    if len(data)!=len(pairs):
        raise ValueError
    return data


def decode(raw):
    data=json.loads(raw.decode("utf-8"),object_pairs_hook=unique_fields)
    if not isinstance(data,dict) or set(data)!={"event_id","external_id","event"}:
        raise ValueError
    if data["event"] not in ("payment.succeeded","payment.canceled"):
        raise ValueError
    for field in ("event_id","external_id"):
        value=data[field]
        if not isinstance(value,str) or str(UUID(value))!=value:
            raise ValueError
        data[field]=UUID(value)
    return data


@transaction.atomic(durable=True)
def accept(event_id,external_id,event):
    guard()
    now=timezone.now()
    job,_=Job.objects.get_or_create(idempotency_key=f"payment.signal:{event_id}",defaults={
        "kind":Job.Kind.PAYMENT_SIGNAL,"priority":0,"available_at":now,
        "max_attempts":8,"expires_at":now+timedelta(days=1)})
    signal,_=PaymentSignal.objects.get_or_create(event_id=event_id,defaults={
        "job":job,"external_id":external_id,"event":event})
    return signal.external_id==external_id and signal.event==event


@csrf_exempt
@require_POST
def receive(request):
    token=settings.SANDBOX_SIGNAL_TOKEN
    if (not settings.ENABLE_FINANCE_SANDBOX or not request.is_secure() or len(token)<32
            or request.META.get("REMOTE_ADDR") not in ("127.0.0.1","::1")):
        raise Http404
    guard()
    auth=request.headers.get("Authorization","")
    if not compare_digest(auth.encode(),f"Bearer {token}".encode()):
        return HttpResponse(status=403)
    if request.content_type!="application/json" or request.headers.get("Content-Encoding"):
        return HttpResponse(status=415)
    length=request.META.get("CONTENT_LENGTH","")
    if not length or not length.isascii() or not length.isdigit() or len(length)>4 or int(length)>1024:
        return HttpResponse(status=413)
    try:
        raw=request.read(1025)
        if len(raw)!=int(length):
            return HttpResponse(status=400)
        data=decode(raw)
    except (ValueError,RecursionError,OSError):
        return HttpResponse(status=400)
    try:
        accepted=accept(**data)
    except DatabaseError:
        return HttpResponse(status=503)
    return HttpResponse(status=200 if accepted else 409)


def process(job,now):
    guard()
    signal=PaymentSignal.objects.select_for_update().get(job=job)
    if signal.processed_at:
        return
    attempt=Attempt.objects.filter(external_id=signal.external_id).first()
    if attempt:
        internal_id=uuid4()
        check(attempt.pk,internal_id)
        signal.verification_id=internal_id
    else:
        signal.unmatched=True
    signal.processed_at=now
    signal.save(update_fields=["processed_at","verification","unmatched"])


@transaction.atomic
def rematch(event_id):
    """Retry a quarantined signal only when its exact external ID has appeared."""
    guard()
    item=PaymentSignal.objects.select_for_update().filter(pk=event_id,unmatched=True).first()
    if not item:
        return False
    attempt=Attempt.objects.filter(external_id=item.external_id).first()
    if not attempt:
        return False
    verification=uuid4()
    check(attempt.pk,verification)
    item.verification_id=verification
    item.unmatched=False
    item.processed_at=timezone.now()
    item.save(update_fields=["processed_at","verification","unmatched"])
    return True
