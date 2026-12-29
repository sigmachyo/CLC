from unittest.mock import patch
from django.test import Client, SimpleTestCase
from django.urls import reverse


class CoverLimits(SimpleTestCase):
    def test_limit_precedes_multipart_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        for name in ("cover_update", "event_cover_update", "group_cover_update", "ministry_cover_update"):
            url = reverse(name, args=["00000000-0000-0000-0000-000000000001"])
            for length,status in (("",411),("-3",400),("10065537",413),("1"*300,413)):
                with patch("django.http.request.HttpRequest._load_post_and_files",
                           side_effect=AssertionError("unexpected multipart parse")):
                    response = client.generic("POST",url,b"x",content_type="multipart/form-data; boundary=a",
                                              CONTENT_LENGTH=length,secure=True)
                self.assertEqual(response.status_code,status)
                self.assertIn("no-store",response["Cache-Control"])
            self.assertEqual(client.post(url,{"action":"remove"},secure=True).status_code,403)
