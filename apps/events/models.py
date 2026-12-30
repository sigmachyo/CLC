import uuid
from django.db import models
from django.db.models import Q, F


from apps.core.constraints import conditional_key


class EventCategory(models.Model):
    code = models.SlugField(max_length=60, unique=True)
    label = models.CharField(max_length=100)
    position = models.PositiveSmallIntegerField(default=0)
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ["position", "label", "pk"]
        constraints = [models.CheckConstraint(condition=~Q(code="") & ~Q(label=""), name="category_not_empty")]

    def __str__(self):
        return self.label


class Event(models.Model):
    cover = models.ForeignKey("content.EditorialImage", null=True, blank=True, on_delete=models.PROTECT)
    generation = models.PositiveBigIntegerField(default=0)
    live_version = models.PositiveIntegerField(blank=True, null=True)
    category = models.ForeignKey(EventCategory, on_delete=models.PROTECT, null=True, blank=True)
    online_description = models.CharField(max_length=300, blank=True)

    class Kind(models.TextChoices):
        ONE_OFF = "one_off", "Разовое"
        RECURRING = "recurring", "Регулярное"
    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        PUBLISHED = "published", "Опубликовано"
        HIDDEN = "hidden", "Скрыто"
        ARCHIVED = "archived", "Архив"
    class RegistrationMode(models.TextChoices):
        NONE = "none", "Свободный вход"
        FREE = "free", "Бесплатная регистрация"
        PAID = "paid", "Платное участие"
    slug = models.SlugField(max_length=160, unique=True)
    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True, max_length=1000)
    description = models.TextField(blank=True, max_length=20000)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.ONE_OFF)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    default_location = models.ForeignKey("church.Location", null=True, blank=True, on_delete=models.PROTECT)
    show_in_calendar = models.BooleanField(default=True)
    show_on_home = models.BooleanField(default=False)
    is_main_service = models.BooleanField(default=False)
    registration_mode = models.CharField(max_length=8, choices=RegistrationMode.choices, default=RegistrationMode.NONE)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=["one_off","recurring"]), name="events_kind_valid"),
            models.CheckConstraint(condition=Q(status__in=["draft","published","hidden","archived"]), name="events_status_valid"),
            models.CheckConstraint(condition=Q(registration_mode__in=["none","free","paid"]), name="events_registration_valid"),
        ]
    def __str__(self):
        return self.title
class EventOccurrence(models.Model):
    preserved = models.BooleanField(default=False)
    class State(models.TextChoices):
        SCHEDULED = "scheduled", "По расписанию"
        POSTPONED = "postponed", "Перенесено"
        CANCELLED = "cancelled", "Отменено"
    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="occurrences")
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    slot_key = models.UUIDField(null=True, blank=True)
    nominal_local_date = models.DateField(null=True, blank=True)
    effective_start_at = models.DateTimeField(null=True, blank=True)
    effective_end_at = models.DateTimeField(null=True, blank=True)
    schedule_state = models.CharField(max_length=12, choices=State.choices, default=State.SCHEDULED)
    location_override = models.ForeignKey("church.Location", null=True, blank=True, on_delete=models.PROTECT)
    rescheduled_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)
    class Meta:
        constraints = [
            models.UniqueConstraint(conditional_key(Q(slot_key__isnull=True), models.F("event")), name="events_single_oneoff"),
            models.UniqueConstraint(conditional_key(Q(slot_key__isnull=False), models.F("event")), "slot_key", "nominal_local_date", name="events_nominal_unique"),
            models.CheckConstraint(condition=(Q(slot_key__isnull=True,nominal_local_date__isnull=True)|Q(slot_key__isnull=False,nominal_local_date__isnull=False)),name="events_slot_pair"),
            models.CheckConstraint(condition=(Q(effective_start_at__isnull=False,effective_end_at__isnull=False,effective_end_at__gt=F("effective_start_at"))|Q(schedule_state="postponed",effective_start_at__isnull=True,effective_end_at__isnull=True)),name="events_valid_interval"),
            models.CheckConstraint(condition=Q(schedule_state__in=["scheduled","postponed","cancelled"]),name="events_occurrence_state"),
        ]
        indexes = [models.Index(fields=["effective_start_at","effective_end_at"],name="events_time_window"),
                   models.Index(fields=["effective_start_at", "id"], name="calendar_chronology")]
    @property
    def cms_reference(self):
        from .exceptions import reference
        return reference(self)

    @property
    def link_query(self):
        if self.pk:
            return f"occurrence={self.public_id}"
        return f"slot={self.slot_key}&day={self.nominal_local_date.isoformat()}"

    @property
    def public_location(self):
        loc = self.location_override or self.event.default_location
        return loc if loc and loc.publicly_permitted else None

class RecurrenceRule(models.Model):
    """Weekly interval rule; effective_to is exclusive, slots use local church time."""
    event = models.ForeignKey(Event,on_delete=models.PROTECT,related_name="recurrence_rules")
    version = models.PositiveIntegerField()
    effective_from = models.DateField()
    effective_to = models.DateField(null=True,blank=True)
    anchor_date = models.DateField()
    interval_weeks = models.PositiveSmallIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event","version"],name="events_rule_version"),
            models.CheckConstraint(condition=Q(interval_weeks__gte=1,interval_weeks__lte=52),name="events_rule_interval"),
            models.CheckConstraint(condition=Q(effective_to__isnull=True)|Q(effective_to__gt=F("effective_from")),name="events_rule_span"),
        ]
        indexes = [models.Index(fields=["event","effective_from","effective_to"],name="events_rule_window")]

class RecurrenceSlot(models.Model):
    rule = models.ForeignKey(RecurrenceRule,on_delete=models.PROTECT,related_name="slots")
    slot_key = models.UUIDField(default=uuid.uuid4,editable=False)
    weekday = models.PositiveSmallIntegerField()  # ISO 1-7
    local_start_time = models.TimeField()
    duration_seconds = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(weekday__gte=1,weekday__lte=7,duration_seconds__gte=1,duration_seconds__lte=604800),name="events_slot_valid"),
            models.UniqueConstraint(fields=["rule","slot_key"],name="events_rule_slot_key"),
            models.UniqueConstraint(fields=["rule","weekday","local_start_time"],name="events_rule_slot_time"),
        ]


class EventRevision(models.Model):
    cover = models.ForeignKey("content.EditorialImage", null=True, blank=True, on_delete=models.PROTECT)
    event = models.ForeignKey(Event, related_name="versions", on_delete=models.PROTECT)
    number = models.PositiveIntegerField()
    author = models.UUIDField()
    saved_at = models.DateTimeField(auto_now=True)
    phase = models.CharField(max_length=12, default="draft")
    title = models.CharField(max_length=200, blank=True)
    summary = models.TextField(max_length=1000, blank=True)
    description = models.TextField(max_length=20000, blank=True)
    category = models.ForeignKey(EventCategory, on_delete=models.PROTECT, null=True, blank=True)
    default_location = models.ForeignKey("church.Location", on_delete=models.PROTECT, null=True, blank=True)
    online_description = models.CharField(max_length=300, blank=True)
    registration_mode = models.CharField(max_length=8, choices=Event.RegistrationMode.choices, default="none")
    show_in_calendar = models.BooleanField(default=True)
    show_on_home = models.BooleanField(default=False)
    is_main_service = models.BooleanField(default=False)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    interval_weeks = models.PositiveSmallIntegerField(null=True, blank=True)
    due = models.DateTimeField(null=True, db_index=True, blank=True)
    grant = models.ForeignKey("accounts.PermissionGrant", on_delete=models.PROTECT, null=True, blank=True)
    grant_version = models.PositiveIntegerField(null=True, blank=True)
    access_version = models.PositiveBigIntegerField(null=True, blank=True)
    source_number = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event", "number"], name="event_revision_number"),
            models.UniqueConstraint(conditional_key(Q(phase="draft"), models.F("event")), name="event_one_draft"),
            models.UniqueConstraint(conditional_key(Q(phase="scheduled"), models.F("event")), name="event_one_schedule"),
            models.CheckConstraint(condition=Q(phase__in=["draft", "published", "cancelled", "blocked"]) |
                Q(phase="scheduled", due__isnull=False, grant__isnull=False, grant_version__isnull=False,
                  access_version__isnull=False), name="event_revision_authority"),
            models.CheckConstraint(condition=Q(registration_mode__in=["none", "free", "paid"]),
                                   name="event_revision_mode"),
            models.CheckConstraint(condition=Q(interval_weeks=None) | Q(interval_weeks__range=(1, 52)),
                                   name="event_revision_repeat"),
            models.CheckConstraint(condition=Q(starts_at=None) | Q(ends_at=None) | Q(ends_at__gt=F("starts_at")),
                                   name="event_revision_times"),
        ]


class EventAudit(models.Model):
    event = models.ForeignKey(Event, on_delete=models.PROTECT)
    generation = models.PositiveBigIntegerField()
    actor = models.UUIDField()
    action = models.CharField(max_length=20)
    at = models.DateTimeField(auto_now_add=True)
    version = models.PositiveIntegerField(null=True)
    occurrence = models.ForeignKey(EventOccurrence, null=True, on_delete=models.PROTECT)
    previous_start = models.DateTimeField(null=True)
    previous_end = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event", "generation"], name="event_audit_generation"),
            models.CheckConstraint(condition=Q(action__in=["save", "publish", "restore", "schedule", "activate",
                "blocked", "unschedule", "hide", "archive", "move", "postpone", "cancel", "extra", "rule", "cover.add", "cover.remove", "cover.withdraw"]),
                name="event_audit_action"),
        ]
