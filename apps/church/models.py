import uuid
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


class RegionalChurch(models.Model):
    city = models.CharField(max_length=100)
    name = models.CharField(max_length=200)
    public_address = models.CharField(max_length=300, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    description = models.CharField(max_length=500, blank=True)
    approved = models.BooleanField(default=False)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(approved=False) | (
            Q(verified_at__isnull=False, withdrawn_at=None) & ~Q(city="") & ~Q(name="") &
            (~Q(email="") | ~Q(website=""))), name="region_source_required")]
        indexes = [models.Index(fields=["city", "name", "id"], condition=Q(approved=True), name="region_order")]


class DirectoryEntry(models.Model):
    """Stable editorial record. Only the linked public projection is used outside CMS."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contact = models.OneToOneField(ContactPoint, null=True, on_delete=models.PROTECT)
    location = models.OneToOneField(Location, null=True, on_delete=models.PROTECT)
    region = models.OneToOneField(RegionalChurch, null=True, on_delete=models.PROTECT)
    draft = models.JSONField(default=dict, blank=True)
    generation = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.CheckConstraint(condition=(
            Q(contact=None, location__isnull=False, region=None) |
            Q(location=None, contact__isnull=False, region=None) |
            Q(location=None, contact=None, region__isnull=False)
        ), name="directory_one_projection")]


class DirectoryAudit(models.Model):
    entry = models.ForeignKey(DirectoryEntry, on_delete=models.PROTECT)
    actor = models.UUIDField()
    generation = models.PositiveIntegerField()
    action = models.CharField(max_length=12)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["entry", "generation"], name="directory_version"),
            models.CheckConstraint(condition=Q(action__in=["save","publish","hide","withdraw"]),
                                   name="directory_action"),
        ]
