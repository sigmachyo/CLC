from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import timedelta
from unittest import skipUnless
from django.db import transaction, connection, close_old_connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone
from .jobs import claim_job,execute_claim,fail_claim,schedule_auth_cleanup,mark_unclaimable
from .models import Job
from apps.accounts.models import VerificationChallenge

class QueueBaseTests(TestCase):
    def test_schedule_idempotent_and_rollback(self):
        now=timezone.now()
        one=schedule_auth_cleanup(now)
        two=schedule_auth_cleanup(now)
        self.assertEqual(one.pk,two.pk)
        try:
            with transaction.atomic():
                schedule_auth_cleanup(now+timedelta(hours=1))
                raise RuntimeError("local rollback")
        except RuntimeError:
            pass
        self.assertEqual(Job.objects.count(),1)

    @skipUnless(connection.vendor=="sqlite","SQLite fail-closed check")
    def test_worker_refuses_sqlite(self):
        with self.assertRaises(RuntimeError): claim_job()

@skipUnlessDBFeature("has_select_for_update_skip_locked")
class ConcurrentQueueTests(TransactionTestCase):
    def setUp(self):
        self.now=timezone.now()
        self.job=schedule_auth_cleanup(self.now)
    def test_claim_completion_and_cleanup(self):
        exp=VerificationChallenge.objects.create(email="expired@example.invalid",flow_digest="x"*64,
            verifier="y"*64,expires_at=self.now-timedelta(seconds=1))
        claim=claim_job(self.now)
        self.assertEqual(claim.job_id,self.job.pk)
        self.assertIsNone(claim_job(self.now))
        self.assertTrue(execute_claim(claim,self.now))
        self.assertFalse(execute_claim(claim,self.now))
        self.assertFalse(VerificationChallenge.objects.filter(pk=exp.pk).exists())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state,"done")

    def test_lease_fence_and_bounded_retry(self):
        first=claim_job(self.now)
        later=self.now+timedelta(seconds=31)
        second=claim_job(later)
        self.assertGreater(second.generation,first.generation)
        self.assertFalse(execute_claim(first,later))
        self.assertTrue(fail_claim(second,later))
        self.assertIsNone(claim_job(later))
        third=claim_job(later+timedelta(seconds=61))
        self.assertIsNotNone(third)
        self.assertTrue(fail_claim(third,later+timedelta(seconds=61)))
        self.job.refresh_from_db()
        self.assertEqual(self.job.state,"failed")
        self.assertEqual(self.job.attempts,3)

    def test_expired_job_terminal(self):
        later=self.now+timedelta(days=2)
        self.assertIsNone(claim_job(later))
        self.assertEqual(mark_unclaimable(later),1)
        self.job.refresh_from_db()
        self.assertEqual(self.job.state,"expired")

    def test_two_workers_claim_one_job(self):
        barrier=Barrier(2)
        def claim():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return claim_job()
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures=[ex.submit(claim) for _ in range(2)]
            results=[f.result(timeout=15) for f in futures]
        self.assertEqual(sum(r is not None for r in results),1)
