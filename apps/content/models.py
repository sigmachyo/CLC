from django.db import models
from django.db.models import Q, F
class Page(models.Model):
    class Code(models.TextChoices):
        ABOUT = "about", "О церкви"
        VISIT = "visit", "Впервые у нас?"
        ALPHA = "alpha", "Альфа-курс"
    code = models.CharField(max_length=10, choices=Code.choices, unique=True)
    generation = models.PositiveBigIntegerField(default=0)
    published_revision = models.ForeignKey("PageRevision", null=True, blank=True, related_name="+", on_delete=models.PROTECT)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(code__in=["about","visit","alpha"]),name="content_page_code")]
class PageRevision(models.Model):
    page = models.ForeignKey(Page, on_delete=models.PROTECT, related_name="revisions")
    working = models.BooleanField(default=False)
    author = models.UUIDField(null=True)
    source_version = models.PositiveIntegerField(null=True)
    checksum = models.CharField(max_length=64, blank=True)
    version_number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, max_length=30000)
    published_at = models.DateTimeField(null=True,blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["page","version_number"],name="content_page_version"),
            models.UniqueConstraint(fields=["page"], condition=Q(working=True), name="one_working_page"),
            models.CheckConstraint(condition=Q(working=False) | Q(published_at=None), name="working_page_private"),
        ]
class Announcement(models.Model):
    class Kind(models.TextChoices):
        INFORMATION = "information", "Информация"
        EVENT = "event", "Мероприятие"
    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        PUBLISHED = "published", "Опубликовано"
        HIDDEN = "hidden", "Скрыто"
        ARCHIVED = "archived", "Архив"
    generation = models.PositiveBigIntegerField(default=0)
    live_version = models.PositiveIntegerField(null=True)
    occurrence = models.ForeignKey("events.EventOccurrence", null=True, blank=True, on_delete=models.PROTECT)
    destination = models.CharField(max_length=10, blank=True)
    slug = models.SlugField(max_length=160,unique=True)
    kind = models.CharField(max_length=12,choices=Kind.choices)
    status = models.CharField(max_length=12,choices=Status.choices,default=Status.DRAFT)
    title = models.CharField(max_length=200,blank=True)
    summary = models.TextField(blank=True,max_length=3000)
    event = models.ForeignKey("events.Event", null=True,blank=True,on_delete=models.PROTECT)
    show_from = models.DateTimeField()
    show_until = models.DateTimeField(null=True, blank=True)
    featured = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)
    class Meta:
        constraints = [
            models.CheckConstraint(condition=(Q(show_until__isnull=False, show_until__gt=F("show_from")) |
                Q(kind="event", occurrence__isnull=False, show_until=None)), name="content_announcement_period"),
            models.CheckConstraint(condition=Q(occurrence=None) | Q(kind="event"), name="announcement_occurrence_type"),
            models.CheckConstraint(condition=Q(destination="") | Q(kind="information", destination__in=["visit", "about", "alpha", "events"]),
                                   name="announcement_cta_allowed"),
            models.CheckConstraint(condition=(Q(kind="information",event__isnull=True)&~Q(title=""))|Q(kind="event",event__isnull=False),name="content_announcement_target"),
            models.CheckConstraint(condition=Q(status__in=["draft","published","hidden","archived"]),name="content_announcement_status"),
        ]
        indexes = [models.Index(fields=["status","show_from","show_until"],name="content_announcement_window")]
    @property
    def display_title(self):
        return self.event.title if self.event_id else self.title

    @property
    def display_summary(self):
        return self.event.summary if self.event_id else self.summary

    @property
    def destination_label(self):
        return dict(Page.Code.choices + [("events", "Мероприятия")]).get(self.destination, "")


class PageBlock(models.Model):
    class Kind(models.TextChoices):
        TEXT = "text", "Раздел с текстом"
        FAQ = "faq", "Вопрос и ответ"
        VISIT = "visit", "Приглашение на первый визит"

    revision = models.ForeignKey(PageRevision, related_name="blocks", on_delete=models.CASCADE)
    position = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=10, choices=Kind.choices)
    heading = models.CharField(max_length=140)
    text = models.TextField(max_length=3000, blank=True)
    hidden = models.BooleanField(default=False)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["revision", "position"], name="page_block_slot"),
            models.CheckConstraint(condition=Q(position__gte=1, position__lte=12), name="page_block_position"),
            models.CheckConstraint(condition=(Q(kind="visit", text="") | (Q(kind__in=["text", "faq"]) & ~Q(text="")))
                                   & ~Q(heading=""), name="page_block_payload"),
        ]


class PageSchedule(models.Model):
    page = models.OneToOneField(Page, on_delete=models.CASCADE)
    revision = models.OneToOneField(PageRevision, on_delete=models.PROTECT)
    due = models.DateTimeField(db_index=True)
    grant = models.ForeignKey("accounts.PermissionGrant", on_delete=models.PROTECT)
    grant_version = models.PositiveIntegerField()
    access_version = models.PositiveBigIntegerField()


class PageAudit(models.Model):
    revision = models.ForeignKey(PageRevision, on_delete=models.PROTECT)
    actor = models.UUIDField()
    at = models.DateTimeField(auto_now_add=True)
    action = models.CharField(max_length=16)
    generation = models.PositiveBigIntegerField()
    checksum = models.CharField(max_length=64)
    reason = models.CharField(max_length=24)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(action__in=[
                "save", "restore", "publish", "hide", "schedule", "cancel", "activate", "blocked"
            ]), name="page_audit_action"),
        ]


class AnnouncementRevision(models.Model):
    announcement = models.ForeignKey(Announcement, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    author = models.UUIDField()
    saved_at = models.DateTimeField(auto_now=True)
    phase = models.CharField(max_length=12, default="draft")
    title = models.CharField(max_length=200, blank=True)
    summary = models.TextField(max_length=3000, blank=True)
    occurrence = models.ForeignKey("events.EventOccurrence", null=True, blank=True, on_delete=models.PROTECT)
    destination = models.CharField(max_length=10, blank=True)
    show_from = models.DateTimeField()
    show_until = models.DateTimeField(null=True, blank=True)
    featured = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)
    grant = models.ForeignKey("accounts.PermissionGrant", null=True, on_delete=models.PROTECT)
    grant_version = models.PositiveIntegerField(null=True)
    access_version = models.PositiveBigIntegerField(null=True)
    source_number = models.PositiveIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["announcement", "number"], name="notice_version_number"),
            models.UniqueConstraint(fields=["announcement"], condition=Q(phase="draft"), name="notice_one_draft"),
            models.UniqueConstraint(fields=["announcement"], condition=Q(phase="scheduled"), name="notice_one_schedule"),
            models.CheckConstraint(condition=Q(phase__in=["draft", "published", "cancelled", "blocked"]) |
                Q(phase="scheduled", grant__isnull=False, grant_version__isnull=False, access_version__isnull=False),
                name="notice_phase_authority"),
            models.CheckConstraint(condition=Q(show_until=None, occurrence__isnull=False) |
                Q(show_until__isnull=False, show_until__gt=F("show_from")), name="notice_version_window"),
            models.CheckConstraint(condition=(Q(occurrence=None, destination__in=["", "about", "visit", "alpha", "events"])
                & ~Q(title="")) | Q(occurrence__isnull=False, title="", summary="", destination=""),
                name="notice_version_source"),
        ]
        indexes = [models.Index(fields=["phase", "show_from"], name="notice_schedule_due")]


class AnnouncementAudit(models.Model):
    announcement = models.ForeignKey(Announcement, on_delete=models.PROTECT)
    generation = models.PositiveBigIntegerField()
    number = models.PositiveIntegerField(null=True)
    actor = models.UUIDField()
    at = models.DateTimeField(auto_now_add=True)
    action = models.CharField(max_length=16)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["announcement", "generation"], name="notice_generation_audit"),
            models.CheckConstraint(condition=Q(action__in=["save", "restore", "schedule", "publish", "hide",
                "cancel", "activate", "blocked"]), name="notice_audit_action"),
        ]
