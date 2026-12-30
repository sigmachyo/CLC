from uuid import uuid4
from django.utils import timezone

from django.db import models
from django.db.models import Q, F


from apps.core.constraints import conditional_key


class Admission(models.Model):
    on_site = models.BooleanField(default=False)
    ticketed = models.BooleanField(default=False)
    checkin_start = models.DateTimeField(null=True,blank=True)
    checkin_end = models.DateTimeField(null=True,blank=True)
    occurrence = models.OneToOneField("events.EventOccurrence",on_delete=models.PROTECT)
    generation = models.PositiveIntegerField(default=1)
    enabled = models.BooleanField(default=False)
    named = models.BooleanField(default=True)
    capacity = models.PositiveIntegerField(null=True,blank=True)
    per_booking = models.PositiveSmallIntegerField(default=10)
    opens_at = models.DateTimeField()
    closes_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(capacity=None)|Q(capacity__gte=1),name="admission_capacity"),
            models.CheckConstraint(condition=Q(per_booking__range=(1,10)),name="admission_group_size"),
            models.CheckConstraint(condition=Q(closes_at__gt=F("opens_at")),name="admission_window"),
            models.CheckConstraint(condition=Q(on_site=False)|Q(ticketed=True),name="desk_requires_ticket"),
            models.CheckConstraint(condition=Q(ticketed=False,checkin_start=None,checkin_end=None) |
                Q(ticketed=True,checkin_start__isnull=False,checkin_end__isnull=False,checkin_end__gt=F("checkin_start")),
                name="ticketed_checkin_window"),
        ]


class GuestProof(models.Model):
    account = models.ForeignKey("accounts.Account",null=True,on_delete=models.CASCADE)
    auth_version = models.PositiveBigIntegerField(null=True)
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    admission = models.ForeignKey(Admission,on_delete=models.PROTECT)
    generation = models.PositiveIntegerField()
    occurrence_revision = models.PositiveIntegerField()
    owner_digest = models.CharField(max_length=64)
    email = models.EmailField()
    quantity = models.PositiveSmallIntegerField()
    verifier = models.CharField(max_length=64)
    failures = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)
    verified_at = models.DateTimeField(null=True)
    used_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(quantity__range=(1,10),failures__lte=5),name="guest_proof_bounds"),
            models.CheckConstraint(condition=Q(account=None,auth_version=None) | Q(account__isnull=False,
                auth_version__isnull=False,verified_at__isnull=False,verifier="",failures=0),name="checkout_verified_account"),
            models.CheckConstraint(condition=Q(used_at=None)|Q(verified_at__isnull=False,verifier="",email=""),
                                   name="guest_proof_consumed"),
        ]


class Booking(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    admission = models.ForeignKey(Admission,on_delete=models.PROTECT,related_name="bookings")
    operation = models.UUIDField(unique=True)
    channel = models.CharField(max_length=8,default="remote")
    staff_actor = models.UUIDField(null=True)
    email = models.EmailField(blank=True)
    verified_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    owner_digest = models.CharField(max_length=64)
    access_until = models.DateTimeField()
    terms_version = models.CharField(max_length=32)

    class Meta:
        indexes = [models.Index(fields=["email","-created_at"],name="guest_recovery_email")]
        constraints = [
            models.CheckConstraint(condition=~Q(terms_version="") & (
                (Q(channel="remote",verified_at__isnull=False,staff_actor=None) & ~Q(email="") & ~Q(owner_digest="")) |
                Q(channel="desk",verified_at=None,staff_actor__isnull=False,email="",owner_digest="")),
                name="booking_contact_channel"),
        ]


class Registration(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    booking = models.ForeignKey(Booking,on_delete=models.PROTECT,related_name="participants")
    position = models.PositiveSmallIntegerField()
    first_name = models.CharField(max_length=80,blank=True)
    last_name = models.CharField(max_length=80,blank=True)
    cancelled_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["booking","position"],name="registration_position"),
            models.CheckConstraint(condition=Q(position__range=(1,10)) & (Q(first_name="",last_name="") |
                (~Q(first_name="") & ~Q(last_name=""))),name="registration_name_pair"),
        ]


class RegistrationAudit(models.Model):
    admission = models.ForeignKey(Admission,on_delete=models.PROTECT)
    generation = models.PositiveIntegerField()
    actor = models.UUIDField(null=True)
    booking = models.ForeignKey(Booking,on_delete=models.PROTECT,null=True)
    participant = models.ForeignKey(Registration,on_delete=models.PROTECT,null=True)
    action = models.CharField(max_length=12)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(action="configure",actor__isnull=False,booking=None,participant=None) |
                Q(action="confirm",booking__isnull=False,participant=None) |
                Q(action="cancel",booking__isnull=False,participant__isnull=False),name="registration_audit_scope"),
            models.UniqueConstraint(conditional_key(Q(action="configure"), models.F("admission")), "generation", name="admission_version_audit"),
            models.UniqueConstraint(conditional_key(Q(action="confirm"), models.F("booking")), name="booking_confirmation"),
            models.UniqueConstraint(conditional_key(Q(action="cancel"), models.F("participant")), name="registration_cancel"),
        ]


class Ticket(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    participant = models.OneToOneField(Registration,on_delete=models.PROTECT)
    number = models.CharField(max_length=16,unique=True)
    generation = models.PositiveIntegerField(default=1)
    token_digest = models.CharField(max_length=64,unique=True)
    encrypted_token = models.BinaryField()
    issued_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True)
    checked_at = models.DateTimeField(null=True)
    checked_by = models.UUIDField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(checked_at=None,checked_by=None) |
                Q(checked_at__isnull=False,checked_by__isnull=False,revoked_at=None),name="ticket_entry_state"),
            models.CheckConstraint(condition=~Q(number="") & ~Q(token_digest="") & Q(generation__gte=1),
                                   name="ticket_identity"),
        ]


class TicketAudit(models.Model):
    reason = models.CharField(max_length=20,blank=True)
    ticket = models.ForeignKey(Ticket,on_delete=models.PROTECT)
    generation = models.PositiveIntegerField()
    actor = models.UUIDField(null=True)
    action = models.CharField(max_length=12)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(action__in=["issue","rotate","revoke"]) |
                Q(action="enter",actor__isnull=False) |
                Q(action="correct",actor__isnull=False,reason__in=["wrong_person","test_scan"]),name="ticket_action"),
            models.UniqueConstraint(fields=["ticket","generation","action"],name="ticket_audit_once"),
        ]


class Recovery(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    email = models.EmailField()
    operation = models.UUIDField(null=True)
    owner_digest = models.CharField(max_length=64)
    verifier = models.CharField(max_length=64)
    failures = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)
    verified_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(failures__lte=5),name="recovery_attempts"),
            models.CheckConstraint(condition=Q(verified_at=None) | Q(verifier="",email=""),
                                   name="recovery_clear_contact"),
        ]


class BookingAccess(models.Model):
    recovery = models.ForeignKey(Recovery,on_delete=models.CASCADE)
    booking = models.ForeignKey(Booking,on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["recovery","booking"],name="guest_access_once")]


class AccountBooking(models.Model):
    booking = models.OneToOneField(Booking, on_delete=models.CASCADE)
    account = models.ForeignKey("accounts.Account", on_delete=models.CASCADE)
    verified_at = models.DateTimeField()
    linked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(linked_at__gte=F("verified_at")), name="booking_link_after_proof")
        ]
        indexes = [models.Index(fields=["account", "-linked_at"], name="account_booking_recent")]


class RosterRead(models.Model):
    admission = models.ForeignKey(Admission, on_delete=models.PROTECT)
    actor = models.UUIDField()
    at = models.DateTimeField(auto_now_add=True)
    page = models.PositiveIntegerField()
    shown = models.PositiveSmallIntegerField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(page__gte=1, shown__lte=30), name="roster_read_bounds")
        ]
