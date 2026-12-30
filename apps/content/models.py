from django.utils import timezone
import uuid
from django.db import models
from django.db.models import Q, F
from apps.core.constraints import conditional_key


class Page(models.Model):
    class Code(models.TextChoices):
        HOME = "home", "Главная"
        ABOUT = "about", "О церкви"
        VISIT = "visit", "Впервые у нас?"
        ALPHA = "alpha", "Альфа-курс"
    code = models.CharField(max_length=10, choices=Code.choices, unique=True)
    generation = models.PositiveBigIntegerField(default=0)
    published_revision = models.ForeignKey("PageRevision", null=True, blank=True, related_name="+", on_delete=models.PROTECT)
    class Meta:
        constraints = [models.CheckConstraint(condition=Q(code__in=["about","visit","alpha","home"]),name="content_page_code")]
class PageRevision(models.Model):
    alpha_event = models.ForeignKey("events.Event", on_delete=models.PROTECT, null=True, blank=True)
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
            models.UniqueConstraint(conditional_key(Q(working=True), models.F("page")), name="one_working_page"),
            models.CheckConstraint(condition=Q(working=False) | Q(published_at=None), name="working_page_private"),
        ]
class Announcement(models.Model):
    cover = models.ForeignKey("EditorialImage", null=True, blank=True, on_delete=models.PROTECT)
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
    def poster_caption(self):
        return (self.display_summary or "").partition("\n")[0]

    @property
    def destination_label(self):
        return dict(Page.Code.choices + [("events", "Мероприятия")]).get(self.destination, "")


class PageBlock(models.Model):
    class Kind(models.TextChoices):
        TEXT = "text", "Раздел с текстом"
        SERVICE = "service", "Богослужение"
        NOTICES = "notices", "Объявления"
        EVENTS = "events", "Мероприятия"
        WELCOME = "welcome", "Знакомство"
        LIFE = "life", "Жизнь церкви"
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
            models.UniqueConstraint(conditional_key(Q(kind__in=["service","notices","events","welcome","life"]), models.F("revision")), "kind", name="homepage_section_once"),
            models.UniqueConstraint(fields=["revision", "position"], name="page_block_slot"),
            models.CheckConstraint(condition=Q(position__gte=1, position__lte=12), name="page_block_position"),
            models.CheckConstraint(condition=(Q(kind__in=["visit","service","notices","events","life"], text="") | Q(kind="welcome") | (Q(kind__in=["text", "faq"]) & ~Q(text="")))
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
    cover = models.ForeignKey("EditorialImage", null=True, blank=True, on_delete=models.PROTECT)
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
            models.UniqueConstraint(conditional_key(Q(phase="draft"), models.F("announcement")), name="notice_one_draft"),
            models.UniqueConstraint(conditional_key(Q(phase="scheduled"), models.F("announcement")), name="notice_one_schedule"),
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
                "cancel", "activate", "blocked", "cover.add", "cover.remove", "cover.withdraw"]), name="notice_audit_action"),
        ]


class Verse(models.Model):
    """Immutable citation and source. Corrections create new reviewed records."""
    text = models.CharField(max_length=700)
    reference = models.CharField(max_length=100)
    passage = models.SlugField(max_length=100)
    translation = models.CharField(max_length=100)
    attribution = models.CharField(max_length=180)
    source = models.CharField(max_length=200)
    valid_from = models.DateField()
    valid_until = models.DateField(null=True, blank=True)
    state = models.CharField(max_length=12, default="draft")
    version = models.PositiveIntegerField(default=1)
    approved_at = models.DateTimeField(null=True)
    disabled_on = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(valid_until=None) | Q(valid_until__gte=F("valid_from")),
                                   name="verse_rights_window"),
            models.CheckConstraint(condition=Q(state__in=["draft","revoked"]) |
                (Q(state__in=["approved","disabled"],approved_at__isnull=False) &
                 ~Q(text="") & ~Q(reference="") & ~Q(translation="") & ~Q(passage="") &
                 ~Q(source="") & ~Q(attribution="")), name="verse_source_required"),
        ]
        indexes = [models.Index(fields=["state","passage","id"], name="verse_pool")]


class VerseCalendarLock(models.Model):
    """Single row used to serialize changes to the verse calendar."""


class VerseDay(models.Model):
    day = models.DateField(primary_key=True)
    verse = models.ForeignKey(Verse,on_delete=models.PROTECT)
    revision = models.PositiveIntegerField(default=1)
    origin = models.CharField(max_length=10)
    assigned_at = models.DateTimeField(auto_now=True)
    image = models.CharField(max_length=100, blank=True)
    size = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(origin__in=["auto","manual","reserve"]), name="verse_day_origin"),
            models.CheckConstraint(condition=Q(image="",size=0) | (~Q(image="") & Q(size__range=(1,512000))),
                                   name="verse_image_bound"),
        ]


class VerseAudit(models.Model):
    verse = models.ForeignKey(Verse,on_delete=models.PROTECT)
    actor = models.UUIDField(null=True)
    action = models.CharField(max_length=12)
    version = models.PositiveIntegerField()
    day = models.DateField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(conditional_key(Q(day__isnull=False), models.F("day")), "version", name="verse_day_revision"),
            models.UniqueConstraint(conditional_key(Q(day=None), models.F("verse")), "version", name="verse_pool_revision"),
            models.CheckConstraint(condition=Q(action__in=["save","approve","disable","revoke"],actor__isnull=False,day=None)
                | Q(action__in=["auto","reserve"],actor=None,day__isnull=False)
                | Q(action="manual",actor__isnull=False,day__isnull=False), name="verse_audit_source"),
        ]


class EditorialImage(models.Model):
    public_id = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    file_key = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    digest = models.CharField(max_length=64)
    size = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    alt = models.CharField(max_length=180)
    rights_ref = models.CharField(max_length=80)
    rights_until = models.DateTimeField(null=True, blank=True)
    creator = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)
    withdrawn_at = models.DateTimeField(null=True)
    withdrawn_by = models.UUIDField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(width__range=(1,1600), height__range=(1,1600),
                size__range=(1,1500000), digest__regex=r"^[0-9a-f]{64}$") & ~Q(alt="") & ~Q(rights_ref=""),
                name="editorial_valid_image"),
            models.CheckConstraint(condition=Q(rights_until=None) | Q(rights_until__gt=F("created_at")),
                                   name="editorial_rights_window"),
            models.CheckConstraint(condition=Q(withdrawn_at=None, withdrawn_by=None) |
                Q(withdrawn_at__gte=F("created_at"), withdrawn_at__isnull=False, withdrawn_by__isnull=False),
                name="editorial_withdrawal"),
        ]

    @property
    def available(self):
        return self.available_at(timezone.now())

    def available_at(self, instant):
        return self.withdrawn_at is None and (self.rights_until is None or instant < self.rights_until)


class CoverAudit(models.Model):
    """Minimal operation identifiers, independent of future image retention."""
    occurred_at = models.DateTimeField(auto_now_add=True)
    actor = models.UUIDField()
    image = models.UUIDField()
    replaced = models.UUIDField(null=True)
    generation = models.PositiveBigIntegerField()
    action = models.CharField(max_length=8)
    announcement = models.ForeignKey(Announcement, null=True, on_delete=models.PROTECT)
    event = models.ForeignKey("events.Event", null=True, on_delete=models.PROTECT)
    group = models.ForeignKey("church.HomeGroup", null=True, on_delete=models.PROTECT)
    ministry = models.ForeignKey("church.Ministry", null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(
                Q(announcement__isnull=False,event=None,group=None,ministry=None) |
                Q(announcement=None,event__isnull=False,group=None,ministry=None) |
                Q(announcement=None,event=None,group__isnull=False,ministry=None) |
                Q(announcement=None,event=None,group=None,ministry__isnull=False)
            ),name="cover_audit_exact_owner"),
            models.CheckConstraint(condition=Q(generation__gte=1) & (
                (Q(action="add") & ~Q(replaced=F("image"))) |
                Q(action__in=["remove","withdraw"],replaced=None)
            ),name="cover_audit_action"),
            *[models.UniqueConstraint(fields=[field,"generation"],name="cover_once_"+field)
              for field in ("announcement","event","group","ministry")],
        ]
        indexes = [
            models.Index(fields=["-occurred_at","-id"],name="cover_history"),
            models.Index(fields=["actor","-occurred_at","-id"],name="cover_history_actor"),
            models.Index(fields=["image","-occurred_at","-id"],name="cover_history_image"),
            models.Index(fields=["replaced","-occurred_at","-id"],name="cover_history_replaced"),
        ]
