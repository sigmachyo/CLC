import uuid
from django.db import models
from django.db.models import Q
from django.core.validators import RegexValidator


class PrayerRequest(models.Model):
    author = models.ForeignKey("accounts.Account", on_delete=models.CASCADE)
    body = models.CharField(max_length=800)
    public_consent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.UUIDField(null=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=Q(approved_at__isnull=True) | Q(public_consent=True, reviewed_by__isnull=False),
            name="church_prayer_publish_consent")]
        ordering = ["-created_at", "-pk"]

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
        indexes = [models.Index(fields=["approved","city","name","id"], name="region_order")]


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


class GroupTerm(models.Model):
    kind = models.CharField(max_length=10)
    name = models.CharField(max_length=70)
    created_by = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=["district", "format"]) & ~Q(name=""), name="group_term_kind"),
            models.UniqueConstraint(fields=["kind", "name"], name="group_term_name"),
        ]


class HomeGroup(models.Model):
    cover = models.ForeignKey("content.EditorialImage", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    draft_cover = models.ForeignKey("content.EditorialImage", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=100)
    district = models.ForeignKey(GroupTerm, on_delete=models.PROTECT, related_name="local_groups")
    category = models.ForeignKey(GroupTerm, on_delete=models.PROTECT, related_name="groups", null=True, blank=True)
    summary = models.CharField(max_length=350, blank=True)
    weekday = models.PositiveSmallIntegerField(null=True, blank=True)
    clock = models.TimeField(null=True, blank=True)
    fallback = models.ForeignKey(ContactPoint, on_delete=models.PROTECT, related_name="fallback_groups")
    contact = models.ForeignKey(ContactPoint, on_delete=models.PROTECT, related_name="direct_groups", null=True, blank=True)
    youth = models.BooleanField(default=False)
    availability = models.CharField(max_length=10, choices=[("open","Принимает новых"),("check","Уточнить возможность"),
                                                         ("paused","Приём приостановлен")], default="check")
    status = models.CharField(max_length=12, default="draft")
    verified_at = models.DateTimeField(null=True)
    generation = models.PositiveIntegerField(default=0)
    draft = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(status__in=["draft","hidden","archived","withdrawn"]) |
                (Q(status="published", verified_at__isnull=False) & ~Q(title="")), name="group_visibility"),
            models.CheckConstraint(condition=(Q(draft_cover=None) | ~Q(draft={})) &
                (~Q(status="withdrawn") | Q(cover=None,draft_cover=None)),name="group_cover_state"),
            models.CheckConstraint(condition=Q(availability__in=["open","check","paused"]), name="group_availability"),
            models.CheckConstraint(condition=Q(weekday=None, clock=None) |
                Q(weekday__isnull=False, weekday__range=(1,7), clock__isnull=False), name="group_time"),
        ]
        indexes = [models.Index(fields=["status","district","category","id"],
                                name="group_directory")]


class GroupAudit(models.Model):
    group = models.ForeignKey(HomeGroup, on_delete=models.PROTECT)
    generation = models.PositiveIntegerField()
    actor = models.UUIDField()
    action = models.CharField(max_length=12)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["group","generation"], name="group_action_unique"),
            models.CheckConstraint(condition=Q(action__in=["save","publish","pause","resume","verify",
                "hide","archive","withdraw","cover.add","cover.remove","cover.revoke"]), name="group_action"),
        ]


class MinistryDirection(models.Model):
    title = models.CharField(max_length=80, unique=True)
    created_by = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]
        constraints = [models.CheckConstraint(condition=~Q(title=""), name="direction_title")]


class Ministry(models.Model):
    cover = models.ForeignKey("content.EditorialImage", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    draft_cover = models.ForeignKey("content.EditorialImage", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=120)
    summary = models.CharField(max_length=350)
    description = models.TextField(max_length=4000, blank=True)
    direction = models.ForeignKey(MinistryDirection, null=True, blank=True, on_delete=models.PROTECT)
    participation = models.CharField(max_length=12, choices=[
        ("info","Информация"),("team","Помощь команде"),("visit","Открытые встречи")])
    instructions = models.CharField(max_length=500, blank=True)
    contact = models.ForeignKey(ContactPoint, null=True, blank=True, on_delete=models.PROTECT)
    note = models.CharField(max_length=200, blank=True)
    event = models.ForeignKey("events.Event", null=True, blank=True, on_delete=models.PROTECT)
    paused = models.BooleanField(default=False)
    status = models.CharField(max_length=12, default="draft")
    verified_at = models.DateTimeField(null=True)
    generation = models.PositiveIntegerField(default=0)
    draft = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["title","pk"]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=["draft","hidden","archived","withdrawn"]) |
                (Q(status="published", verified_at__isnull=False) & ~Q(title="") & ~Q(summary="")),
                name="ministry_visibility"),
            models.CheckConstraint(condition=Q(participation__in=["info","team","visit"]), name="ministry_mode"),
            models.CheckConstraint(condition=Q(note="") | Q(event=None), name="ministry_schedule"),
            models.CheckConstraint(condition=(Q(draft_cover=None) | ~Q(draft={})) &
                (~Q(status="withdrawn") | Q(cover=None,draft_cover=None)),name="ministry_cover_state"),
        ]
        indexes = [models.Index(fields=["status","direction","title","id"],
                                name="ministry_directory")]


class MinistryAudit(models.Model):
    ministry = models.ForeignKey(Ministry, on_delete=models.PROTECT)
    generation = models.PositiveIntegerField()
    action = models.CharField(max_length=12)
    actor = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["ministry","generation"], name="ministry_version"),
            models.CheckConstraint(condition=Q(action__in=["save","publish","pause","resume","verify",
                "hide","archive","withdraw","cover.add","cover.remove","cover.revoke"]), name="ministry_action"),
        ]
