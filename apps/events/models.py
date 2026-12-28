import uuid
from django.db import models
from django.db.models import Q, F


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
            models.UniqueConstraint(fields=["event"],condition=Q(slot_key__isnull=True),name="events_single_oneoff"),
            models.UniqueConstraint(fields=["event","slot_key","nominal_local_date"],condition=Q(slot_key__isnull=False),name="events_nominal_unique"),
            models.CheckConstraint(condition=(Q(slot_key__isnull=True,nominal_local_date__isnull=True)|Q(slot_key__isnull=False,nominal_local_date__isnull=False)),name="events_slot_pair"),
            models.CheckConstraint(condition=(Q(effective_start_at__isnull=False,effective_end_at__isnull=False,effective_end_at__gt=F("effective_start_at"))|Q(schedule_state="postponed",effective_start_at__isnull=True,effective_end_at__isnull=True)),name="events_valid_interval"),
            models.CheckConstraint(condition=Q(schedule_state__in=["scheduled","postponed","cancelled"]),name="events_occurrence_state"),
        ]
        indexes = [models.Index(fields=["effective_start_at","effective_end_at"],name="events_time_window"),
                   models.Index(fields=["effective_start_at", "id"], name="calendar_chronology")]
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
