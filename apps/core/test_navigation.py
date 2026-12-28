from django.test import TestCase,override_settings
from apps.accounts.tests import SANDBOX


class NavigationTests(TestCase):
    def test_disabled_links(self):
        page=self.client.get("/",secure=True)
        for link in ("/tickets/","/accounts/login/","/staff/","/news/","/prayer/"):
            self.assertNotContains(page,f'href="{link}"')
        self.assertContains(page,'id="site-menu"',count=1)

    @override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
    def test_gates(self):
        for path in ("/","/events/","/live/","/library/"):
            page=self.client.get(path,secure=True)
            self.assertContains(page,'aria-current="page"')
            self.assertContains(page,'href="/tickets/"')
            self.assertContains(page,'href="/accounts/login/"')
        for path in ("/accounts/login/","/tickets/","/staff/login/"):
            self.assertNotContains(self.client.get(path,secure=True),'id="site-menu"')
