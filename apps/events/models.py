import uuid
from django.db import models
from django.db.models import Q, F
class Event(models.Model):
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
        indexes = [models.Index(fields=["effective_start_at","effective_end_at"],name="events_time_window")]
    @property
    def public_location(self):
        loc = self.location_override or self.event.default_location
        return loc if loc and loc.publicly_permitted else None
