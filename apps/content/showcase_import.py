"""Offline initial data for the isolated presentation only. Never called by migrations."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone as clock

from apps.library.models import CatalogReference, LibraryAudit, Material, Source
from apps.library.services import identity, link
from .covers import stage_image, readable
from .models import Announcement, AnnouncementAudit, AnnouncementRevision
from .notices import record as record_notice
from .showcase_church import import_church

DATA = Path(__file__).with_name("showcase_data")
ACTOR = uuid5(NAMESPACE_URL, "urn:kclc:showcase:import")
CHECKED = datetime(2026, 12, 29, 20, tzinfo=timezone.utc)
# Review deadline for the local simulation, not a licence for publication.
REVIEW = CHECKED + timedelta(days=90)
POSTERS = (
    ("conference", "mens-conference-2027", "Мужская конференция", "2027-02-28",
     "27 февраля 2027 · Красноярск · Участие бесплатное\n\n"
     "Встретимся, чтобы вместе поразмышлять над словами Христа о служении и поговорить о том, "
     "как следовать за Ним в повседневной жизни.\n\n"
     "Спикеры — Данил Кононов, Илья Кононов и Андрей Шмидт.\n\n"
     "Нужна регистрация. Время и площадка пока не опубликованы. На стенде запись не ведётся."),
)


def import_posters(files):
    # Keep the older poster in editorial history while the calendar dates are reconciled.
    prayer = Announcement.objects.select_for_update().filter(
        slug="post-i-molitva", status="published", generation=1, live_version=1,
        cover__creator=ACTOR,
    ).first()
    if prayer:
        prayer.status = "hidden"
        record_notice(prayer, ACTOR, "hide", prayer.live_version)
    for position, (filename, slug, title, end, summary) in enumerate(POSTERS):
        until = datetime.fromisoformat(end + "T00:00:00+07:00")
        if until <= clock.now():
            continue
        existing = Announcement.objects.select_related("cover").filter(slug=slug).first()
        if existing:
            if existing.cover and existing.cover.available and not readable(existing.cover):
                raise ValidationError("Отсутствует файл баннера. Проверьте хранилище стенда.")
            continue
        file = DATA / (filename + ".webp")
        upload = SimpleUploadedFile(file.name, file.read_bytes(), "image/webp")
        image = files.enter_context(stage_image(dict(image=upload, alt=title,
            rights_ref="LOCAL-DEMO-ONLY", rights_until=until)))
        image.creator = ACTOR
        image.save()
        values = dict(title=title, summary=summary, show_from=CHECKED, show_until=until,
                      position=position, cover=image)
        item = Announcement.objects.create(slug=slug, status="published", kind="information",
                                           generation=1, live_version=1, **values)
        AnnouncementRevision.objects.create(announcement=item, number=1, author=ACTOR,
                                            phase="published", **values)
        AnnouncementAudit.objects.create(announcement=item, generation=1, number=1, actor=ACTOR, action="publish")


def import_catalog():
    materials, sources, audits, references = [], [], [], []
    existing = set(CatalogReference.objects.values_list("material_id", flat=True))
    originals = set(LibraryAudit.objects.filter(actor=ACTOR, generation=1).values_list("material_id", flat=True))
    claimed_sources = set(Source.objects.exclude(material_id__in=originals).values_list("provider", "external_id"))
    catalog = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
    catalog += json.loads((DATA / "official_media.json").read_text(encoding="utf-8"))
    catalog += json.loads((DATA / "official_archive.json").read_text(encoding="utf-8"))
    for row in catalog:
        pk = uuid5(ACTOR, row["key"])
        if pk in existing or claimed_sources.intersection(row["sources"].items()):
            continue
        references.append(CatalogReference(material_id=pk, origin_key=row["key"], section=row["section"],
                                           original_publication=row["published"]))
        # Initial pilot databases predate catalog provenance. Preserve all editorial changes.
        if pk in originals:
            Material.objects.filter(pk=pk, generation=1, status="published").update(
                recorded=row.get("recorded"), title=row["title"], speaker=row["speaker"])
            continue
        ready = bool(row["sources"])
        published = (datetime.fromisoformat(row["published"]+"T00:00:00+07:00")
                     if row["published"] else CHECKED)
        material = Material(id=pk, kind=row["kind"], title=row["title"], speaker=row["speaker"],
                            summary=row["summary"], duration=row["duration"], recorded=row.get("recorded"),
                            status="published" if ready else "draft",
                            generation=1, published_at=published if ready else None)
        if not ready:
            material.draft = {key:row[key] for key in ("title", "kind", "speaker", "summary")}
        material.clean_fields(exclude=[] if ready else ["published_at"])
        materials.append(material)
        for provider, external_id in row["sources"].items():
            source = Source(material=material, provider=provider, external_id=external_id,
                            priority=1 if provider=="rutube" else 2, checked_at=CHECKED,
                            expires_at=REVIEW, state="approved", external_only=row.get("external_only", False))
            if not link(source) or identity(link(source)) != (provider, external_id):
                raise ValidationError("Проверьте источник медиатеки.")
            sources.append(source)
            claimed_sources.add((provider, external_id))
        audits.append(LibraryAudit(material=material, generation=1, actor=ACTOR, action="publish" if ready else "save"))
    Material.objects.bulk_create(materials)
    CatalogReference.objects.bulk_create(references)
    Source.objects.bulk_create(sources)
    LibraryAudit.objects.bulk_create(audits)


def import_showcase():
    if not getattr(settings, "LOCAL_PRESENTATION", False) or not settings.DEBUG:
        raise ValidationError("Импорт доступен только на локальном стенде.")
    with ExitStack() as files, transaction.atomic():
        import_posters(files)
        import_catalog()
        import_church(ACTOR, CHECKED)
        import_daily_readings()


def import_daily_readings():
    from .models import Verse
    from .verses import plan

    readings = (
        ("psalm-22-1", "Псалом 22:1", "Господь — Пастырь мой; я ни в чем не буду нуждаться."),
        ("john-14-27", "Иоанна 14:27", "Мир оставляю вам, мир Мой даю вам; не так, как мир дает, "
         "Я даю вам. Да не смущается сердце ваше и да не устрашается."),
    )
    for passage, reference, text in readings:
        Verse.objects.get_or_create(passage=passage, translation="Синодальный перевод", defaults={
            "reference": reference, "text": text, "attribution": "Синодальная Библия, 1876",
            "source": "Синодальная Библия, издание 1876 года", "valid_from": CHECKED.date(),
            "state": "approved", "approved_at": CHECKED,
        })
    plan()
