from django.core.exceptions import PermissionDenied
from django.test import Client, SimpleTestCase, override_settings
from django.urls import include, path


def fail(request):
    raise RuntimeError("internal-diagnostic-marker")


def deny(request):
    raise PermissionDenied("internal-diagnostic-marker")


urlpatterns = [
    path("test-failure/", fail),
    path("test-denied/", deny),
    path("", include("kclc.urls")),
]


@override_settings(DEBUG=False, ROOT_URLCONF=__name__)
class ErrorPageTests(SimpleTestCase):
    databases = {"default"}

    def test_public_errors_offer_safe_return(self):
        client = Client(raise_request_exception=False)
        for url, status in (("/test-denied/", 403), ("/missing-page/", 404), ("/test-failure/", 500)):
            with self.subTest(status=status):
                response = client.get(url)
                self.assertEqual(response.status_code, status)
                self.assertContains(response, 'href="/"', status_code=status)
                self.assertNotContains(response, "internal-diagnostic-marker", status_code=status)
                self.assertNotContains(response, "Traceback", status_code=status)
