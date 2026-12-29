from datetime import timedelta

from django.test import TransactionTestCase,override_settings
from django.utils import timezone
from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.billing import test_settlement,settlement
from apps.events.services import create_one_off
from apps.core.models import Job


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class DashboardTests(TransactionTestCase):
    rate=test_settlement.SettlementTests.rate
    intent=test_settlement.SettlementTests.intent

    def setUp(self):
        test_settlement.SettlementTests.setUp(self)
        self.staff.grants.all().update(revoked_at=timezone.now())
        self.second=create_one_off(slug="second",title="Закрытая для сотрудника встреча",
            starts_at=self.now+timedelta(days=1),ends_at=self.now+timedelta(days=2),
            status="published",registration_mode="free")

    def grant(self,cap,meeting=None):
        return PermissionGrant.objects.create(staff=self.staff,capability=cap,scope_type="event" if meeting else "global",
            event=meeting.event if meeting else None,valid_from=timezone.now())

    def test_scoped(self):
        self.grant("event.manage",self.meeting)
        page=self.client.get("/manage/",secure=True)
        self.assertContains(page,self.meeting.event.title)
        self.assertNotContains(page,self.second.event.title)
        self.assertNotContains(page,"Создать мероприятие")
        self.assertNotContains(page,"Создать объявление")
        self.assertNotContains(page,'id="site-menu"')
        self.assertNotContains(page,'href="/staff/payments/"')
        self.grant("event.manage")
        page=self.client.get("/staff/",secure=True)
        self.assertContains(page,"Создать мероприятие")
        self.assertContains(page,self.second.event.title)

    def test_review(self):
        settlement.check(self.pk)
        self.grant("finance.view",self.second)
        self.assertNotContains(self.client.get("/manage/",secure=True),self.meeting.event.title)
        grant=self.grant("finance.view",self.meeting)
        page=self.client.get("/manage/",secure=True)
        self.assertContains(page,"Проверить платежи")
        self.assertNotContains(page,"guest@example.invalid")
        grant.revoked_at=timezone.now()
        grant.save(update_fields=["revoked_at"])
        self.assertNotContains(self.client.get("/manage/",secure=True),"Проверить платежи")

    def test_role_separation(self):
        self.grant("content.view")
        Job.objects.filter(kind="payment.check").update(state="failed")
        self.assertNotContains(self.client.get("/manage/",secure=True),"Фоновая задача")
        self.grant("system.status")
        page=self.client.get("/manage/",secure=True)
        self.assertContains(page,"Фоновая задача")
        self.assertNotContains(page,str(self.pk))
        self.assertNotContains(page,"Создать объявление")

    def test_conflict_after_terminal_state_on_dashboard(self):
        self.grant("finance.view",self.meeting)
        settlement.simulate(self.pk,"failed")
        settlement.check(self.pk)
        self.assertNotContains(self.client.get("/manage/",secure=True),"Проверить платежи")
        settlement.simulate(self.pk,"success")
        settlement.check(self.pk)
        page=self.client.get("/manage/",secure=True)
        self.assertContains(page,f"/staff/payments/{self.meeting.public_id}/?state=attention")
        self.assertNotContains(page,self.second.event.title)
