from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.church.models import Location
from apps.events.models import EventOccurrence
from apps.library.models import CatalogReference, Material, Source
from apps.library.services import visible
from .models import Announcement, Page
from .showcase_import import import_showcase, CHECKED, POSTERS, REVIEW


@override_settings(DEBUG=True, LOCAL_PRESENTATION=True)
class PresentationTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        storage = override_settings(EDITORIAL_STORAGE=Path(temp.name))
        storage.enable()
        self.addCleanup(storage.disable)
        clock = patch("django.utils.timezone.now", return_value=CHECKED)
        clock.start()
        self.addCleanup(clock.stop)

    def test_repeat_and_withdraw(self):
        import_showcase()
        self.assertEqual(visible().count(), 617)
        self.assertEqual(Source.objects.count(), 636)
        self.assertEqual(CatalogReference.objects.count(), 620)
        self.assertEqual(Material.objects.filter(status="draft").count(), 3)
        page = self.client.get("/library/")
        self.assertEqual({row.kind for row in page.context["page"]}, set(Material.Kind.values))
        for draft in Material.objects.filter(status="draft"):
            self.assertEqual(self.client.get(reverse("material", args=[draft.pk])).status_code, 404)
        self.assertEqual(Announcement.objects.count(), 1)
        for kind, count in (("service",154),("sermon",147),("worship",46),("podcast",270)):
            page = self.client.get("/library/", {"kind":kind})
            self.assertEqual(page.context["page"].paginator.count, count)
        episode = Material.objects.get(sources__external_id="kclcfamily/478537")
        url = reverse("material", args=[episode.pk])
        self.assertContains(self.client.get(url), "https://kclcfamily.podster.fm/e/478537")
        self.assertContains(self.client.post("/search/", {"q":"что скрывают"}), url)
        episode.sources.update(state="revoked")
        import_showcase()
        self.assertEqual(visible().count(), 616)
        self.assertEqual(self.client.get(url).status_code, 404)
        with patch("django.utils.timezone.now", return_value=REVIEW):
            self.assertFalse(visible().exists())

    def test_archive_audio_and_external_video_have_distinct_playback(self):
        import_showcase()
        response = self.client.get("/library/", {"q": "почтении Ашаев", "kind": "podcast", "sort": "oldest"})
        self.assertContains(response, "https://kclcfamily.podster.fm/1/download/audio.mp3")
        self.assertContains(response, "sort=oldest")
        worship = Material.objects.get(sources__external_id="355ef8fd3aef456348ef77771f65d425")
        response = self.client.get(reverse("material", args=[worship.pk]))
        self.assertContains(response, "https://rutube.ru/video/355ef8fd3aef456348ef77771f65d425/")
        self.assertNotContains(response, "data-embed")
        self.assertNotContains(response, "data-play")

    def test_notice_expires(self):
        import_showcase()
        notice = Announcement.objects.get(slug="mens-conference-2027")
        url = reverse("announcement_detail", args=[notice.slug])
        cover = reverse("cover_public", args=[notice.slug, notice.cover.public_id])
        for day in (27, 28):
            when = datetime.fromisoformat(f"2027-02-{day}T00:00:00+07:00")
            with patch("django.utils.timezone.now", return_value=when):
                for route in ["/", "/events/"]:
                    html = self.client.get(route).content.decode()
                    self.assertEqual(url in html, day == 27)
                    self.assertEqual(cover in html, day == 27)
                self.assertEqual(self.client.get(reverse("conference")).status_code, 302 if day == 27 else 404)
                self.assertEqual(self.client.get(cover).status_code, 200 if day == 27 else 404)
                hits = self.client.post(reverse("search"), {"q": "мужская конференция"})
                self.assertEqual(url in hits.content.decode(), day == 27)

    def test_church_snapshot_preserves_editorial_changes(self):
        main_room = Location.objects.create(
            name="ДК «Комбайностроителей» · основной зал",
            public_address="Красноярск, ул. Бограда, 134",
            approved=True, catalog_visible=True, verified_at=CHECKED,
        )
        Location.objects.create(
            name="Левый берег · конференц-зал отеля «Золотое сечение»",
            public_address="Красноярск, ул. Партизана Железняка, 38",
            approved=True, catalog_visible=True, verified_at=CHECKED,
        )
        old_poster = ("prayer", "post-i-molitva", "Пост и молитва", "2027-01-16", "11–15 января 2027")
        with patch("apps.content.showcase_import.POSTERS", (old_poster, *POSTERS)):
            import_showcase()
        import_showcase()
        self.assertContains(self.client.get("/about/"), "1995 году")
        self.assertContains(self.client.get("/alpha/"), "одиннадцать недель")
        self.assertContains(self.client.get("/visit/"), "mailto:office@kclc.ru")
        self.assertContains(self.client.get("/locations/"), "8 Марта, 24Г")
        self.assertContains(self.client.get("/events/"), "Клуб друзей")
        self.assertContains(self.client.get("/"), "<h1>Клуб друзей</h1>", html=True)
        main_room.public_address = "Красноярск, адрес из справочника"
        main_room.save(update_fields=["public_address"])
        for path in ("/", "/visit/", "/locations/", "/events/voskresnoe-bogosluzhenie/"):
            self.assertContains(self.client.get(path), main_room.public_address)
        self.assertEqual(Announcement.objects.get(slug="post-i-molitva").status, "hidden")
        Page.objects.filter(code="about").update(published_revision=None)
        EventOccurrence.objects.filter(event__slug="club-2027-01-02").update(schedule_state="cancelled")
        import_showcase()
        self.assertNotContains(self.client.get("/about/"), "1995 году")
        row = EventOccurrence.objects.get(event__slug="club-2027-01-02")
        self.assertEqual(row.schedule_state, "cancelled")

    @override_settings(LOCAL_PRESENTATION=False)
    def test_disabled(self):
        with self.assertRaises(ValidationError):
            import_showcase()
        self.assertFalse(Material.objects.exists())

    def test_rollback(self):
        with patch("apps.content.showcase_import.import_catalog", side_effect=ValidationError("bad")):
            with self.assertRaises(ValidationError):
                import_showcase()
        self.assertFalse(Announcement.objects.exists())
        from django.conf import settings
        self.assertFalse(list(settings.EDITORIAL_STORAGE.iterdir()))
