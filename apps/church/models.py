from django.db import models
from django.db.models import Q
from django.core.validators import RegexValidator
class Location(models.Model):
    name = models.CharField(max_length=200)
    public_address = models.CharField(max_length=300, blank=True)
    approved = models.BooleanField(default=False)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    catalog_visible = models.BooleanField(default=False)
    def __str__(self):
        return self.name
    @property
    def publicly_permitted(self):
        return self.approved and self.verified_at is not None and self.withdrawn_at is None
class ContactPoint(models.Model):
    class Kind(models.TextChoices):
        PHONE = "phone", "Телефон"
        EMAIL = "email", "Электронная почта"
    kind = models.CharField(max_length=10, choices=Kind.choices)
    label = models.CharField(max_length=100)
    value = models.CharField(max_length=254)
    approved = models.BooleanField(default=False)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    position = models.PositiveIntegerField(default=0)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=["phone","email"]), name="church_contact_kind")]
    def clean(self):
        from django.core.validators import validate_email
        if self.kind == self.Kind.EMAIL:
            validate_email(self.value)
        elif self.kind == self.Kind.PHONE:
            RegexValidator(r"^\+[1-9][0-9]{7,14}$", "Используйте международный формат.")(self.value)
