"""Render a transactional confirmation in memory. Never dispatch to a transport."""
from datetime import timedelta

from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from apps.accounts.verification import _digest
from apps.core.models import Job
from apps.registration.models import Booking
from .models import DeliveryIntent
from .pricing import guard


def binding(booking):
    return _digest("billing-contact",booking.pk,booking.email,booking.verified_at)


@transaction.atomic
def enqueue(order, *, revision=0):
    guard()
    now=timezone.now()
    key = f"billing.notice:{order.pk}"
    if revision:
        key += f":move:{revision}"
    job,created=Job.objects.get_or_create(idempotency_key=key,
        defaults={"kind":Job.Kind.BILLING_NOTICE,"priority":1,"available_at":now,
                  "expires_at":now+timedelta(days=1)})
    if created:
        DeliveryIntent.objects.create(order=order,revision=revision,job=job,contact_binding=binding(order.booking))
    return job


def enqueue_move(row):
    from .models import Order
    orders = Order.objects.filter(admission__occurrence=row, state="confirmed",
        booking__participants__cancelled_at=None).select_related("booking").distinct()
    for order in orders.iterator(chunk_size=100):
        enqueue(order, revision=row.revision)


def render_confirmation(moved=False):
    context={"link":"https://kclc.example.invalid"+reverse("guest_tickets")}
    template="billing/moved." if moved else "billing/notice."
    return tuple(render_to_string(template+ext,context) for ext in ("txt","html"))


def simulate(job,now):
    guard()
    notice=DeliveryIntent.objects.select_for_update().get(job=job)
    if notice.simulated_at or notice.suppressed_at:
        return
    booking=Booking.objects.select_for_update(of=("self",)).filter(purchase=notice.order,
        purchase__state="confirmed",verified_at__isnull=False,
        admission__occurrence__schedule_state="scheduled",admission__occurrence__event__status="published").first()
    if (booking and booking.email.endswith("@example.invalid") and binding(booking)==notice.contact_binding
            and booking.participants.filter(cancelled_at=None).exists()):
        plain,html=render_confirmation(moved=bool(notice.revision))
        if not plain.strip() or not html.strip():
            raise ValueError("Empty confirmation template")
        notice.simulated_at=now
    else:
        notice.suppressed_at=now
    notice.save(update_fields=["simulated_at","suppressed_at"])
