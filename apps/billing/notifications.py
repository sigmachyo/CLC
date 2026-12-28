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
def enqueue(order):
    guard()
    now=timezone.now()
    job,created=Job.objects.get_or_create(idempotency_key=f"billing.notice:{order.pk}",
        defaults={"kind":Job.Kind.BILLING_NOTICE,"priority":1,"available_at":now,
                  "expires_at":now+timedelta(days=1)})
    if created:
        DeliveryIntent.objects.create(order=order,job=job,contact_binding=binding(order.booking))
    return job


def render_confirmation():
    context={"link":"https://kclc.example.invalid"+reverse("guest_tickets")}
    return tuple(render_to_string("billing/notice."+ext,context) for ext in ("txt","html"))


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
        plain,html=render_confirmation()
        if not plain.strip() or not html.strip():
            raise ValueError("Empty confirmation template")
        notice.simulated_at=now
    else:
        notice.suppressed_at=now
    notice.save(update_fields=["simulated_at","suppressed_at"])
