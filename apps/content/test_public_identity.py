from django.test import TestCase
from django.urls import reverse


class PublicIdentityTests(TestCase):
    def test_visit_distinguishes_hall_and_office(self):
        page = self.client.get(reverse("visit"))
        self.assertContains(page, "основном зале ДК")
        self.assertContains(page, "Офис церкви")
        self.assertContains(page, "11:00")

    def test_documents_are_separate(self):
        page = self.client.get(reverse("policies"))
        for name in ("personal_text", "privacy_text"):
            self.assertContains(page, reverse(name))
            document = self.client.get(reverse(name))
            self.assertContains(document, "<summary>", count=19)
            self.assertContains(document, "25 августа 2026")
            self.assertContains(document, "1022400010698")
        self.assertNotContains(page, "<form")

    def test_home_uses_local_assets(self):
        page = self.client.get("/")
        self.assertContains(page, "brand/logo.png")
        self.assertNotContains(page, 'src="https://')

    def test_notice_expires(self):
        from datetime import date
        from unittest.mock import patch
        for day in (27, 28):
            with patch("apps.content.public_notice.timezone.localdate", return_value=date(2027, 2, day)):
                page = self.client.get("/")
                self.assertEqual("Мужская конференция" in page.content.decode(), day == 27)
                self.assertEqual(self.client.get(reverse("conference")).status_code, 200 if day == 27 else 404)
                self.assertEqual(reverse("conference") in self.client.get("/events/").content.decode(), day == 27)
                hits = self.client.post(reverse("search"), {"q": "мужская конференция"})
                self.assertEqual(reverse("conference") in hits.content.decode(), day == 27)

    def test_local_destinations(self):
        from django.test import override_settings
        from apps.church.directory import sites
        with override_settings(REGION_WEBSITE_HOSTS=("kclc.ru", "new.KCLC.ru.", "church.example.invalid")):
            self.assertEqual(sites(), ("https://church.example.invalid/",))
        for route in ("home", "about", "visit", "events", "places", "privacy_text", "personal_text", "policies"):
            page = self.client.get(reverse(route))
            self.assertEqual(page.status_code, 200)
            self.assertNotRegex(page.content.decode().lower(), r'(?:href|src|action)="[^"]*kclc[.]ru')

    def test_showcase_directory(self):
        from showcase import load_public_examples
        load_public_examples()
        self.assertEqual(self.client.get(reverse("ministries")).context["page"].paginator.count, 12)
        self.assertContains(self.client.get(reverse("places")), "Робеспьера, 29")
        self.assertContains(self.client.post(reverse("search"), {"q": "Свердловская"}), "Правый берег")
        page = self.client.get(reverse("ministries"), {"q": "Медиа"})
        self.assertContains(page, "Работа с видео")
        self.assertNotContains(page, "Знакомство с христианством")
        detail = self.client.get(reverse("ministry", args=[page.context["page"][0].pk]))
        self.assertContains(detail, "Работа с видео")
