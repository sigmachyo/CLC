from uuid import uuid4

from django.db import models
from django.db.models import Q, F


from apps.core.constraints import conditional_key


class Material(models.Model):
    class Kind(models.TextChoices):
        SERVICE = "service","Богослужения"
        SERMON = "sermon","Проповеди"
        WORSHIP = "worship","Прославление"
        PODCAST = "podcast","Подкасты"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    title = models.CharField(max_length=180)
    kind = models.CharField(max_length=12,choices=Kind.choices)
    summary = models.CharField(max_length=1200,blank=True)
    speaker = models.CharField(max_length=100,blank=True)
    recorded = models.DateField(null=True,blank=True)
    duration = models.PositiveIntegerField(null=True,blank=True)
    status = models.CharField(max_length=12,default="draft")
    published_at = models.DateTimeField(null=True)
    generation = models.PositiveIntegerField(default=0)
    draft = models.JSONField(default=dict,blank=True)

    @property
    def runtime(self):
        if not self.duration:
            return ""
        minutes, seconds = divmod(self.duration, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=["service","sermon","worship","podcast"]),name="library_kind"),
            models.CheckConstraint(condition=Q(status__in=["draft","hidden","archived","revoked"]) |
                (Q(status="published",published_at__isnull=False) & ~Q(title="")),name="library_publication"),
            models.CheckConstraint(condition=Q(duration=None)|Q(duration__range=(1,86400)),name="library_duration"),
        ]
        indexes = [models.Index(fields=["status","-published_at","id"],name="library_latest")]


class CatalogReference(models.Model):
    """Stable provenance of an imported item, independent of the hosting platform."""
    material = models.OneToOneField(Material, on_delete=models.CASCADE, related_name="catalog")
    origin_key = models.CharField(max_length=80, unique=True)
    section = models.CharField(max_length=16)
    original_publication = models.DateField(null=True)
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(origin_key__regex=r"^(video|episode)-[0-9]+$"),
                                   name="catalog_key_format"),
            models.CheckConstraint(condition=Q(section__in=[*Material.Kind.values, "conference"]),
                                   name="catalog_section"),
        ]


class Source(models.Model):
    channel = models.ForeignKey("Channel",on_delete=models.PROTECT,null=True)
    class Provider(models.TextChoices):
        RUTUBE = "rutube","RUTUBE"
        YOUTUBE = "youtube","YouTube"
        PODSTER = "podster","Podster"
        VK = "vk","VK Видео"

    material = models.ForeignKey(Material,on_delete=models.PROTECT,related_name="sources")
    provider = models.CharField(max_length=12,choices=Provider.choices)
    external_id = models.CharField(max_length=180)
    external_only = models.BooleanField(default=False)
    priority = models.PositiveSmallIntegerField(default=10)
    checked_at = models.DateTimeField(null=True)
    expires_at = models.DateTimeField()
    state = models.CharField(max_length=12,default="pending")

    class Meta:
        ordering = ["priority","pk"]
        constraints = [
            models.UniqueConstraint(fields=["provider","external_id"],name="library_source_identity"),
            models.CheckConstraint(condition=Q(provider__in=["rutube","youtube","podster","vk"]) & ~Q(external_id=""),
                                   name="library_provider"),
            models.CheckConstraint(condition=Q(state__in=["pending","revoked"]) |
                Q(state="approved",checked_at__isnull=False,expires_at__gt=F("checked_at")),name="library_rights"),
        ]
        indexes = [models.Index(fields=["material","state","expires_at"],name="library_sources")]


class LibraryAudit(models.Model):
    material = models.ForeignKey(Material,on_delete=models.PROTECT)
    generation = models.PositiveIntegerField()
    source = models.ForeignKey(Source,on_delete=models.PROTECT,null=True)
    actor = models.UUIDField()
    action = models.CharField(max_length=12)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["material","generation"],name="library_revision"),
            models.CheckConstraint(condition=Q(action__in=["save","publish","hide","archive","revoke"],source=None) |
                Q(action__in=["attach","approve","block"],source__isnull=False),name="library_action"),
        ]


class Channel(models.Model):
    provider = models.CharField(max_length=12,choices=Source.Provider.choices)
    identifier = models.SlugField(max_length=100)
    owner = models.CharField(max_length=100)
    kind = models.CharField(max_length=12,choices=Material.Kind.choices)
    priority = models.PositiveSmallIntegerField(default=10)
    enabled = models.BooleanField(default=False)
    expires_at = models.DateTimeField()
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider","identifier"],name="library_channel_identity"),
            models.CheckConstraint(condition=Q(provider__in=["rutube","youtube","podster","vk"]) &
                Q(kind__in=["service","sermon","worship","podcast"]) & ~Q(identifier="") & ~Q(owner=""),
                name="library_channel_scope"),
        ]


class ChannelAudit(models.Model):
    channel = models.ForeignKey(Channel,on_delete=models.PROTECT)
    actor = models.UUIDField()
    version = models.PositiveIntegerField()
    action = models.CharField(max_length=12)
    imported = models.PositiveSmallIntegerField(default=0)
    skipped = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["channel","version"],name="library_channel_version"),
            models.CheckConstraint(condition=Q(action__in=["create","approve","import","stop"]),
                                   name="library_channel_action"),
        ]


class Broadcast(models.Model):
    occurrence = models.OneToOneField("events.EventOccurrence",on_delete=models.PROTECT)
    generation = models.PositiveIntegerField(default=0)
    hidden = models.BooleanField(default=False)


class BroadcastSource(models.Model):
    extended = models.BooleanField(default=False)
    meeting_revision = models.PositiveIntegerField(default=0)
    broadcast = models.ForeignKey(Broadcast,on_delete=models.PROTECT,related_name="bindings")
    provider = models.CharField(max_length=12,choices=Source.Provider.choices)
    external_id = models.CharField(max_length=64)
    priority = models.PositiveSmallIntegerField()
    state = models.CharField(max_length=10,default="unknown")
    observed_at = models.DateTimeField(null=True)
    expires_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider","external_id"],name="live_external_identity"),
            models.CheckConstraint(condition=Q(provider__in=["youtube","rutube","vk"]) & ~Q(external_id=""),
                                   name="live_video_platform"),
            models.CheckConstraint(condition=Q(state="live",observed_at__isnull=False,
                expires_at__isnull=False,expires_at__gt=F("observed_at")) |
                Q(state__in=["unknown","ended","blocked"],expires_at=None),name="live_finite_confirmation"),
        ]


class BroadcastAudit(models.Model):
    broadcast = models.ForeignKey(Broadcast,on_delete=models.PROTECT)
    source = models.ForeignKey(BroadcastSource,on_delete=models.PROTECT,null=True)
    generation = models.PositiveIntegerField()
    actor = models.UUIDField()
    action = models.CharField(max_length=12)
    reason = models.CharField(max_length=60)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["broadcast","generation"],name="live_audit_generation"),
            models.UniqueConstraint(conditional_key(Q(action="extend"), models.F("source")), name="live_one_extension"),
            models.CheckConstraint(condition=Q(action__in=["bind","live","extend","ended","block","hide"]) &
                                   ~Q(reason=""),name="live_audit_action"),
        ]
