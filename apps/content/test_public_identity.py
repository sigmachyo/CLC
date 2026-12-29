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
        for host in ("kclc.ru", "new.kclc.ru"):
            self.assertContains(page, f'https://{host}/privacy-policy/')
        self.assertNotContains(page, "<form")

    def test_home_uses_local_assets(self):
        page = self.client.get("/")
        self.assertContains(page, "brand/logo.png")
        self.assertNotContains(page, 'src="https://')

    def test_notice_expires(self):
        from datetime import date
        from unittest.mock import patch
        for day in (27, 28):
            with patch("apps.content.views.timezone.localdate", return_value=date(2027, 2, day)):
                page = self.client.get("/")
                self.assertEqual("Мужская конференция" in page.content.decode(), day == 27)

    def test_showcase_directory(self):
        from showcase import load_public_examples
        load_public_examples()
        page = self.client.get(reverse("ministries"), {"q": "Медиа"})
        self.assertContains(page, "Работа с видео")
        self.assertNotContains(page, "Знакомство с христианством")
        detail = self.client.get(reverse("ministry", args=[page.context["page"][0].pk]))
        self.assertContains(detail, "Работа с видео")
