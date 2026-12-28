from unittest.mock import patch

from django.db import OperationalError
from django.test import TestCase


class ProbeTests(TestCase):
    def test_isolate_db_failure(self):
        with patch("apps.core.views.connection.cursor",side_effect=OperationalError("internal detail")):
            self.assertEqual(self.client.get("/livez/").status_code,200)
            for url in ("/readyz/","/healthz/"):
                response=self.client.get(url)
                self.assertEqual(response.status_code,503)
                self.assertEqual(response.json(),{"status":"unavailable"})
                self.assertEqual(response["Cache-Control"],"no-store")

    def test_safe_only(self):
        with self.assertNumQueries(0):
            self.assertEqual(self.client.head("/livez/").status_code,200)
        with self.assertNumQueries(1):
            self.assertEqual(self.client.get("/readyz/").status_code,200)
        self.assertEqual(self.client.post("/readyz/").status_code,405)
