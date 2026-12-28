from django.test import SimpleTestCase
from django.urls import resolve,Resolver404


class ClosedLegacyRoutes(SimpleTestCase):
    def test_no_handler_or_redirect(self):
        for path in (
            "/donate/gateway/123/", "/donate/success/", "/donate/fail/",
            "/events/legacy/register/", "/news/", "/news/legacy/", "/library/bible/plan/",
            "/library/bible/complete/", "/library/kids/", "/user/fake/", "/api/user/1/toggle-friend/",
            "/api/verses/favorite/", "/prayer/", "/prayer/my/", "/prayer/add/",
            "/api/push/subscribe/", "/api/push/test/", "/api/debug/stream-status/",
            "/api/ministries/1/apply/", "/api/upload-pastor-photo/", "/admin/",
        ):
            with self.subTest(path=path):
                with self.assertRaises(Resolver404):
                    resolve(path)
                for method in (self.client.get,self.client.post):
                    response=method(path,secure=True)
                    self.assertIn(response.status_code,(404,410))
                    self.assertEqual(response["Cache-Control"],"no-store")
                    self.assertNotIn("Location",response)
