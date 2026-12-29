from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from django.core.management import call_command
from django.db import connection,close_old_connections
from django.test import TransactionTestCase,override_settings
from django.utils import timezone
from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.content import test_cms
from .models import Job,ServicePulse
from .system import heartbeat


@override_settings(**SANDBOX)
class SystemTests(TransactionTestCase):
    setUp=test_cms.EditorTests.setUp
    path="/manage/system/"

    def grant(self):
        return PermissionGrant.objects.create(staff=self.staff,capability="system.status",
            scope_type="global",valid_from=timezone.now())

    def test_scoped_read(self):
        self.assertEqual(self.client.get(self.path,secure=True).status_code,403)
        grant=self.grant()
        now=timezone.now()
        heartbeat("worker",now-timedelta(minutes=2))
        Job.objects.create(kind="payment.signal",state="failed",completed_at=now,
            available_at=now,expires_at=now+timedelta(days=1),idempotency_key="private-id")
        response=self.client.get(self.path,secure=True)
        self.assertContains(response,"Сведения устарели")
        self.assertContains(response,"Нет достоверных данных")
        self.assertContains(response,"Сверка входящего сигнала")
        self.assertNotContains(response,"private-id")
        self.assertEqual(response["Cache-Control"],"no-store")
        self.assertNotContains(self.client.get(self.path+"?kind=auth.cleanup",secure=True),"Попыток")
        self.assertEqual(self.client.get(self.path+"?kind=invalid",secure=True).status_code,404)
        self.assertEqual(self.client.post(self.path,secure=True).status_code,405)
        grant.revoked_at=now
        grant.save(update_fields=["revoked_at"])
        self.assertEqual(self.client.get(self.path,secure=True).status_code,403)

    @skipUnless(connection.vendor=="postgresql","worker leases")
    def test_commands(self):
        self.grant()
        call_command("schedule_kclc_jobs")
        with patch("apps.core.management.commands.run_kclc_worker.signal.signal"):
            call_command("run_kclc_worker",once=True)
        self.assertContains(self.client.get(self.path,secure=True),"Недавно работал",count=2)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_racing_updates(self):
        barrier=Barrier(2)
        now=timezone.now()
        def run(when):
            try:
                barrier.wait(timeout=5)
                heartbeat("worker",when)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(run,[now,now-timedelta(seconds=10)]))
        self.assertEqual(ServicePulse.objects.get().observed_at,now)
