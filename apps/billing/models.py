import uuid
from django.db import models
from django.db.models import F,Q


class Rate(models.Model):
    admission=models.ForeignKey("registration.Admission",on_delete=models.PROTECT,related_name="rates")
    title=models.CharField(max_length=100)
    terms=models.CharField(max_length=350,blank=True)
    enabled=models.BooleanField(default=False)
    amount=models.PositiveIntegerField()
    starts=models.DateTimeField()
    ends=models.DateTimeField()
    early_amount=models.PositiveIntegerField(null=True,blank=True)
    early_start=models.DateTimeField(null=True,blank=True)
    early_end=models.DateTimeField(null=True,blank=True)
    quota=models.PositiveIntegerField(null=True,blank=True)
    position=models.PositiveSmallIntegerField(default=0)
    version=models.PositiveIntegerField(default=1)

    class Meta:
        ordering=["position","pk"]
        constraints=[
            models.UniqueConstraint(fields=["admission","title"],name="rate_name"),
            models.CheckConstraint(condition=Q(ends__gt=F("starts")) & ~Q(title=""),name="rate_period"),
            models.CheckConstraint(condition=Q(quota=None)|Q(quota__gt=0),name="rate_quota"),
            models.CheckConstraint(condition=Q(early_amount=None,early_start=None,early_end=None) |
                Q(early_amount__isnull=False,early_start__isnull=False,early_end__isnull=False,
                  early_amount__lt=F("amount"),early_start__gte=F("starts"),early_end__lte=F("ends"),
                  early_end__gt=F("early_start")),name="rate_early_window"),
        ]

    def __str__(self):
        return self.title


class Promotion(models.Model):
    admission=models.ForeignKey("registration.Admission",on_delete=models.PROTECT,related_name="promotions")
    rates=models.ManyToManyField(Rate,related_name="offers")
    code=models.SlugField(max_length=32)
    starts=models.DateTimeField()
    ends=models.DateTimeField()
    enabled=models.BooleanField(default=False)
    percent=models.PositiveSmallIntegerField(null=True,blank=True)
    discount=models.PositiveIntegerField(null=True,blank=True)
    quota=models.PositiveIntegerField(null=True,blank=True)
    version=models.PositiveIntegerField(default=1)

    class Meta:
        constraints=[
            models.UniqueConstraint(fields=["admission","code"],name="promotion_code"),
            models.CheckConstraint(condition=Q(ends__gt=F("starts")) & ~Q(code=""),name="promotion_period"),
            models.CheckConstraint(condition=Q(quota=None)|Q(quota__gt=0),name="promotion_quota"),
            models.CheckConstraint(condition=Q(percent__isnull=False,percent__range=(1,100),discount=None) |
                Q(percent=None,discount__isnull=False,discount__gt=0),name="promotion_one_discount"),
        ]


class PricingAudit(models.Model):
    actor=models.UUIDField()
    rate=models.ForeignKey(Rate,on_delete=models.PROTECT,null=True)
    promotion=models.ForeignKey(Promotion,on_delete=models.PROTECT,null=True)
    version=models.PositiveIntegerField()
    before=models.JSONField(default=dict)
    after=models.JSONField()
    created_at=models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints=[
            models.CheckConstraint(condition=Q(rate=None,promotion__isnull=False) |
                Q(rate__isnull=False,promotion=None),name="price_audit_object"),
            models.UniqueConstraint(fields=["rate","version"],name="price_audit_rate"),
            models.UniqueConstraint(fields=["promotion","version"],name="price_audit_promotion"),
        ]


class Order(models.Model):
    account=models.ForeignKey("accounts.Account",null=True,on_delete=models.SET_NULL)
    id=models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    operation=models.UUIDField(unique=True)
    admission=models.ForeignKey("registration.Admission",on_delete=models.PROTECT,related_name="orders")
    booking=models.OneToOneField("registration.Booking",null=True,on_delete=models.PROTECT,related_name="purchase")
    generation=models.PositiveIntegerField()
    occurrence_revision=models.PositiveIntegerField()
    owner_digest=models.CharField(max_length=64)
    email=models.EmailField(blank=True)
    verified_at=models.DateTimeField()
    participants=models.JSONField(default=list)
    amount=models.PositiveBigIntegerField()
    currency=models.CharField(max_length=3,default="RUB")
    state=models.CharField(max_length=12,default="pending")
    reserved=models.BooleanField(default=False)
    review_at=models.DateTimeField()
    created_at=models.DateTimeField(auto_now_add=True)
    access_until=models.DateTimeField()
    terms_version=models.CharField(max_length=40)

    class Meta:
        constraints=[
            models.CheckConstraint(condition=Q(currency="RUB") & ~Q(terms_version=""),name="sandbox_order_terms"),
            models.CheckConstraint(condition=Q(state="confirmed",booking__isnull=False,reserved=False,email="") |
                Q(state__in=["pending","review"],booking=None) | Q(state="failed",booking=None,reserved=False),
                name="order_fulfillment"),
        ]
        indexes=[models.Index(fields=["state","review_at"],name="order_recheck"),
            models.Index(fields=["account","-created_at","id"],condition=Q(account__isnull=False),name="orders_by_account"),
            models.Index(fields=["email","-created_at","id"],condition=Q(state__in=["pending","review"]),
                         name="open_order_recovery")]


class OrderLine(models.Model):
    order=models.ForeignKey(Order,on_delete=models.PROTECT,related_name="lines")
    position=models.PositiveSmallIntegerField()
    rate=models.ForeignKey(Rate,on_delete=models.PROTECT)
    promotion=models.ForeignKey(Promotion,on_delete=models.PROTECT,null=True)
    registration=models.OneToOneField("registration.Registration",on_delete=models.PROTECT,null=True,related_name="line")
    title=models.CharField(max_length=100)
    terms=models.CharField(max_length=350,blank=True)
    rate_version=models.PositiveIntegerField()
    promo_version=models.PositiveIntegerField(null=True)
    early=models.BooleanField()
    base=models.PositiveIntegerField()
    discount=models.PositiveIntegerField()
    total=models.PositiveIntegerField()

    class Meta:
        ordering=["position"]
        constraints=[
            models.UniqueConstraint(fields=["order","position"],name="order_line_position"),
            models.CheckConstraint(condition=Q(position__range=(1,10),total=F("base")-F("discount")),
                                   name="order_line_arithmetic"),
            models.CheckConstraint(condition=Q(promotion=None,promo_version=None,discount=0) |
                Q(promotion__isnull=False,promo_version__isnull=False,early=False),name="order_line_promotion"),
        ]


class Attempt(models.Model):
    id=models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    order=models.OneToOneField(Order,on_delete=models.PROTECT)
    external_id=models.UUIDField(unique=True,default=uuid.uuid4)
    merchant=models.CharField(max_length=32,default="kclc-local")
    provider=models.CharField(max_length=16,default="sandbox")
    amount=models.PositiveBigIntegerField()
    currency=models.CharField(max_length=3,default="RUB")
    state=models.CharField(max_length=12,default="pending")
    created_at=models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints=[
            models.CheckConstraint(condition=Q(merchant="kclc-local",provider="sandbox",amount__gt=0,currency="RUB"),
                                   name="sandbox_only"),
            models.CheckConstraint(condition=Q(state__in=["pending","unknown","success","failed"]),
                                   name="sandbox_attempt_state"),
        ]


class OrderAudit(models.Model):
    order=models.ForeignKey(Order,on_delete=models.PROTECT)
    action=models.CharField(max_length=16)
    created_at=models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints=[
            models.UniqueConstraint(fields=["order","action"],name="order_milestone"),
            models.CheckConstraint(condition=Q(action__in=["create","review","confirm","fail","mismatch","unknown"]),
                                   name="order_action"),
        ]


class SandboxSnapshot(models.Model):
    external_id=models.UUIDField(primary_key=True)
    reference=models.UUIDField()
    merchant=models.CharField(max_length=32)
    currency=models.CharField(max_length=3)
    amount=models.PositiveBigIntegerField()
    status=models.CharField(max_length=12)

    class Meta:
        constraints=[models.CheckConstraint(condition=Q(status__in=["success","failed","pending","unknown"]),
                                            name="simulated_payment_status")]


class PaymentCheck(models.Model):
    requested_by=models.UUIDField(null=True)
    signal=models.UUIDField(primary_key=True,default=uuid.uuid4)
    attempt=models.ForeignKey(Attempt,on_delete=models.PROTECT)
    result=models.CharField(max_length=16)
    checked_at=models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes=[
            models.Index(fields=["attempt","-checked_at","-signal"],name="payment_recent_check"),
            models.Index(fields=["attempt"],condition=Q(result="conflict"),name="payment_conflict"),
        ]
        constraints=[models.CheckConstraint(condition=Q(result__in=["pending","success","failed","unknown",
            "mismatch","conflict","review"]),name="payment_check_result")]


class DeliveryIntent(models.Model):
    job=models.OneToOneField("core.Job",on_delete=models.PROTECT,null=True)
    contact_binding=models.CharField(max_length=64,blank=True)
    simulated_at=models.DateTimeField(null=True)
    suppressed_at=models.DateTimeField(null=True)

    class Meta:
        constraints=[
            models.CheckConstraint(condition=Q(simulated_at=None)|Q(suppressed_at=None),name="delivery_one_result"),
            models.UniqueConstraint(fields=["order", "revision"], name="billing_notice_per_change"),
            models.CheckConstraint(condition=Q(job=None,contact_binding="",simulated_at=None,suppressed_at=None)|
                (Q(job__isnull=False)&~Q(contact_binding="")),name="delivery_contact_binding"),
        ]

    revision=models.PositiveBigIntegerField(default=0)  # 0 = confirmation, otherwise occurrence revision
    order=models.ForeignKey(Order,on_delete=models.PROTECT)
    created_at=models.DateTimeField(auto_now_add=True)


class ReceiptFact(models.Model):
    attempt=models.OneToOneField(Attempt,on_delete=models.PROTECT,related_name="receipt")
    received_at=models.DateTimeField()
    amount=models.PositiveBigIntegerField()

    class Meta:
        constraints=[models.CheckConstraint(condition=Q(amount__gt=0),name="positive_receipt")]


class ExternalCorrection(models.Model):
    document=models.UUIDField(primary_key=True)
    receipt=models.ForeignKey(ReceiptFact,on_delete=models.PROTECT)
    amount=models.PositiveBigIntegerField()
    occurred_at=models.DateTimeField()
    recorded_at=models.DateTimeField(auto_now_add=True)
    actor=models.ForeignKey("accounts.StaffAccess",on_delete=models.PROTECT)
    accepted=models.BooleanField()

    class Meta:
        constraints=[models.CheckConstraint(condition=Q(amount__gt=0),name="positive_correction")]


class SandboxStatement(models.Model):
    document=models.UUIDField(primary_key=True,default=uuid.uuid4)
    external_id=models.UUIDField()
    amount=models.PositiveBigIntegerField()
    occurred_at=models.DateTimeField()

    class Meta:
        constraints=[models.CheckConstraint(condition=Q(amount__gt=0),name="positive_statement")]


class OrderAccess(models.Model):
    recovery = models.ForeignKey("registration.Recovery", on_delete=models.CASCADE)
    order = models.ForeignKey(Order, on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["recovery", "order"], name="guest_order_access_once")
        ]


class ExportAudit(models.Model):
    operation=models.UUIDField(primary_key=True)
    actor=models.ForeignKey("accounts.StaffAccess",on_delete=models.PROTECT)
    admission=models.ForeignKey("registration.Admission",on_delete=models.PROTECT)
    first=models.DateField()
    last=models.DateField()
    created_at=models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints=[models.CheckConstraint(condition=Q(last__gte=F("first")),name="export_interval")]


class PaymentSignal(models.Model):
    """Minimal local simulator envelope. No provider payload or customer data."""
    event_id = models.UUIDField(primary_key=True)
    external_id = models.UUIDField(db_index=True)
    event = models.CharField(max_length=20)
    job = models.OneToOneField("core.Job", on_delete=models.PROTECT)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True)
    verification = models.OneToOneField(PaymentCheck, null=True, on_delete=models.PROTECT)
    unmatched = models.BooleanField(default=False)

    class Meta:
        indexes=[models.Index(fields=["received_at","event_id"],condition=Q(unmatched=True),name="unmatched_signals")]
        constraints = [
            models.CheckConstraint(condition=Q(event__in=["payment.succeeded","payment.canceled"]),
                                   name="local_signal_type"),
            models.CheckConstraint(condition=Q(processed_at=None,verification=None,unmatched=False) |
                Q(processed_at__isnull=False,verification=None,unmatched=True) |
                Q(processed_at__isnull=False,verification__isnull=False,unmatched=False),
                name="local_signal_disposition"),
        ]


class PaymentRead(models.Model):
    actor = models.UUIDField()
    admission = models.ForeignKey("registration.Admission", on_delete=models.PROTECT)
    selection = models.CharField(max_length=10)
    shown = models.PositiveSmallIntegerField()
    occurred_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(shown__lte=25,
                selection__in=["all","attention","pending","confirmed","failed","review"]),
                name="payment_read_scope"),
        ]
        indexes = [models.Index(fields=["admission","-occurred_at"],name="payment_read_time")]
