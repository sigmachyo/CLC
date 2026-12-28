"""Small isolated public-search benchmark. Run via Django test runner only."""
from statistics import median
from time import perf_counter

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.church.models import Ministry


class SearchMeasure(TestCase):
    def test_synthetic_cards(self):
        Ministry.objects.bulk_create([Ministry(title=f"Направление {i}",summary="Учебный пример",
            participation="info",verified_at=timezone.now(),status="published") for i in range(1000)])
        durations = []
        for i in range(15):
            start = perf_counter()
            with CaptureQueriesContext(connection) as captured:
                result = self.client.post("/search/",{"q":"Направление 774"})
            durations.append((perf_counter()-start)*1000)
            self.assertContains(result,"Направление 774")
            self.assertEqual(len(result.context["items"]),1)
        print(f"1000 cards, 15 serial POST, median {median(durations):.1f} ms, max {max(durations):.1f} ms, "
              f"last request {len(captured)} SQL statements including transaction control")
