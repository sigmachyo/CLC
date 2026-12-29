from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core import mail
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import VerificationChallenge
from apps.accounts.tests import SANDBOX
from apps.accounts.verification import issue_signup, verify_signup
from . import jobs, otp
from .models import Job


@override_settings(**SANDBOX)
class InteractiveDelivery(TransactionTestCase):
    def setUp(self):
        self.flow = uuid4()

    def issue(self):
        return issue_signup("person@example.invalid", flow_id=self.flow)

    def test_commit_and_rollback(self):
        with transaction.atomic():
            self.issue()
            self.assertTrue(Job.objects.filter(state="queued").exists())
            self.assertFalse(mail.outbox)
            transaction.set_rollback(True)
        self.assertFalse(Job.objects.exists())
        self.assertFalse(VerificationChallenge.objects.exists())
        with patch.object(otp,"send_mail",wraps=mail.send_mail) as send:
            with transaction.atomic():
                pk = self.issue()
                self.assertFalse(send.called)
            self.assertEqual(send.call_count, 1)
        job = Job.objects.get()
        self.assertIsNone(job.encrypted_code)
        self.assertEqual(job.state, "done")
        self.assertTrue(verify_signup(pk, flow_id=self.flow, code=mail.outbox[0].body.split()[-1]))

    def test_unknown_not_replayed(self):
        with patch.object(otp,"send_mail",side_effect=TimeoutError):
            self.issue()
        job = Job.objects.get()
        self.assertEqual(job.failure_code, "uncertain")
        self.assertIsNone(job.encrypted_code)
        otp.immediate(job.pk)
        self.assertFalse(mail.outbox)

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_retry_competes_with_worker(self):
        def outage(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            raise ConnectionRefusedError
        with patch.object(otp, "send_mail", side_effect=outage):
            pk = self.issue()
        job = Job.objects.get()
        self.assertEqual(job.state, "queued")
        self.assertIsNotNone(job.encrypted_code)
        self.assertIsNone(jobs.claim_job())
        Job.objects.update(available_at=timezone.now())
        barrier = Barrier(2)

        def run(immediate):
            try:
                barrier.wait(timeout=10)
                if immediate:
                    otp.immediate(job.pk)
                else:
                    claim = jobs.claim_job()
                    if claim:
                        jobs.execute_claim(claim)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(run, [True, False]))
        self.assertEqual(len(mail.outbox), 1)
        job.refresh_from_db()
        self.assertEqual(job.attempts, 2)
        self.assertIsNone(job.encrypted_code)
        self.assertTrue(verify_signup(pk, flow_id=self.flow, code=mail.outbox[0].body.split()[-1]))

    def test_revoked_suppressed(self):
        with patch.object(otp, "immediate"):
            pk = self.issue()
        VerificationChallenge.objects.filter(pk=pk).update(revoked_at=timezone.now(), verifier="")
        job = Job.objects.get()
        otp.immediate(job.pk)
        job.refresh_from_db()
        self.assertFalse(mail.outbox)
        self.assertEqual(job.failure_code, "inactive")
        self.assertIsNone(job.encrypted_code)

    @skipUnless(connection.vendor == "postgresql", "worker maintenance")
    def test_expired_erases_payload(self):
        with patch.object(otp, "immediate"):
            self.issue()
        jobs.mark_unclaimable(timezone.now()+timedelta(hours=1))
        self.assertIsNone(Job.objects.get().encrypted_code)

    def test_browser_outage(self):
        with patch.object(otp, "send_mail", side_effect=TimeoutError):
            response = self.client.post("/accounts/signup/", {"email":"guest@example.invalid"}, follow=True, secure=True)
        self.assertContains(response, "Отправка не подтверждена")
        self.assertContains(response, "Получить новый код")

    @skipUnless(connection.vendor == "postgresql", "worker maintenance")
    def test_interrupted_dispatch_cannot_be_replayed(self):
        with patch.object(otp, "immediate"):
            self.issue()
        first = jobs.claim_job()
        Job.objects.update(failure_code="dispatching")
        self.assertIsNone(jobs.claim_job(timezone.now()+timedelta(minutes=1)))
        self.assertFalse(jobs.execute_claim(first))
        self.assertEqual(Job.objects.get().failure_code, "uncertain")
        self.assertIsNone(Job.objects.get().encrypted_code)
        self.assertFalse(mail.outbox)
