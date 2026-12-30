from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.library.models import CatalogReference, Material, Source
from apps.library.services import visible
from .models import Announcement
from .showcase_import import import_showcase, CHECKED, REVIEW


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
        self.assertEqual(visible().count(), 85)
        self.assertEqual(Source.objects.count(), 104)
        self.assertEqual(CatalogReference.objects.count(), 88)
        self.assertEqual(Material.objects.filter(status="draft").count(), 3)
        page = self.client.get("/library/")
        self.assertEqual({row.kind for row in page.context["page"]}, set(Material.Kind.values))
        for draft in Material.objects.filter(status="draft"):
            self.assertEqual(self.client.get(reverse("material", args=[draft.pk])).status_code, 404)
        self.assertEqual(Announcement.objects.count(), 2)
        for kind, count in (("service",7),("sermon",25),("worship",28),("podcast",25)):
            page = self.client.get("/library/", {"kind":kind})
            self.assertEqual(page.context["page"].paginator.count, count)
        episode = Material.objects.get(sources__external_id="kclcfamily/478537")
        url = reverse("material", args=[episode.pk])
        self.assertContains(self.client.get(url), "https://kclcfamily.podster.fm/e/478537")
        self.assertContains(self.client.post("/search/", {"q":"что скрывают"}), url)
        episode.sources.update(state="revoked")
        import_showcase()
        self.assertEqual(visible().count(), 84)
        self.assertEqual(self.client.get(url).status_code, 404)
        with patch("django.utils.timezone.now", return_value=REVIEW):
            self.assertFalse(visible().exists())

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
