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
