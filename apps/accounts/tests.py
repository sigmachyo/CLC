from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import re
from threading import Barrier
from uuid import uuid4
from unittest import skipUnless
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction, connection, close_old_connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from apps.events.services import create_one_off
from .models import Account, EmailIdentity, SocialIdentity, VerificationChallenge, StaffAccess, StaffSession, PermissionGrant
from .verification import issue_signup,verify_signup,complete_signup,password_account
from .policy import allows

SANDBOX=dict(ENABLE_LOCAL_AUTH_SANDBOX=True,VERIFICATION_HMAC_KEY="test-only-proof-key-separate-from-django-secret-1234",
             EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
             PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
PASS="Long unique test password! 934718"

@override_settings(**SANDBOX)
class SignupProofTests(TestCase):
    def proof(self,email="person@example.invalid",flow=None):
        flow=flow or uuid4()
        with self.captureOnCommitCallbacks(execute=True):
            cid=issue_signup(email,flow_id=flow)
        self.assertIsNotNone(cid)
        code=re.search(r"\b[0-9]{6}\b",mail.outbox[-1].body).group()
        return cid,code,flow

    def test_only_verified_address_creates_account(self):
        cid,code,flow=self.proof()
        self.assertEqual(Account.objects.count(),0)
        self.assertIsNone(complete_signup(cid,flow_id=flow,password=PASS))
        ch=VerificationChallenge.objects.get(pk=cid)
        self.assertNotEqual(ch.verifier,code)
        self.assertFalse(verify_signup(cid,flow_id=uuid4(),code=code))
        self.assertTrue(verify_signup(cid,flow_id=flow,code=code))
        self.assertFalse(verify_signup(cid,flow_id=flow,code=code))
        account=complete_signup(cid,flow_id=flow,password=PASS)
        self.assertTrue(account.is_active)
        self.assertEqual(account.first_name,"")
        self.assertEqual(account.emails.get().email,"person@example.invalid")
        self.assertEqual(password_account("PERSON@example.invalid",PASS).pk,account.pk)
        self.assertIsNone(password_account("person@example.invalid","wrong"))
        self.assertIsNone(complete_signup(cid,flow_id=flow,password=PASS))
        ch.refresh_from_db()
        self.assertEqual(ch.email,"")
        self.assertEqual(ch.verifier,"")

    def test_bad_attempts_revoke_and_expired_fails(self):
        cid,code,flow=self.proof()
        bad="000000" if code!="000000" else "111111"
        for _ in range(5): self.assertFalse(verify_signup(cid,flow_id=flow,code=bad))
        self.assertEqual(VerificationChallenge.objects.get(pk=cid).attempts,5)
        self.assertFalse(verify_signup(cid,flow_id=flow,code=code))
        cid,code,flow=self.proof("other@example.invalid")
        VerificationChallenge.objects.filter(pk=cid).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertFalse(verify_signup(cid,flow_id=flow,code=code))

    def test_rate_limits_and_no_auto_link(self):
        cid,code,flow=self.proof("Alias+tag@example.invalid")
        self.assertIsNone(issue_signup("Alias+tag@example.invalid",flow_id=flow))
        self.assertTrue(verify_signup(cid,flow_id=flow,code=code))
        existing=complete_signup(cid,flow_id=flow,password=PASS)
        cid,code,flow=self.proof("alias+tag@example.invalid")
        self.assertTrue(verify_signup(cid,flow_id=flow,code=code))
        self.assertIsNone(complete_signup(cid,flow_id=flow,password=PASS))
        self.assertEqual(Account.objects.count(),1)
        self.assertEqual(existing.emails.get().email,"alias+tag@example.invalid")

    def test_unverified_email_does_not_reserve_claim(self):
        pending=Account.objects.create()
        EmailIdentity.objects.create(account=pending,email="same@example.invalid")
        cid,code,flow=self.proof("same@example.invalid")
        self.assertTrue(verify_signup(cid,flow_id=flow,code=code))
        created=complete_signup(cid,flow_id=flow,password=PASS)
        self.assertIsNotNone(created)
        self.assertNotEqual(created.pk,pending.pk)
        self.assertFalse(pending.is_active)

    @override_settings(ENABLE_LOCAL_AUTH_SANDBOX=False)
    def test_gate_off(self):
        with self.assertRaises(PermissionDenied): issue_signup("person@example.invalid",flow_id=uuid4())

class StaffPolicyTests(TestCase):
    def setUp(self):
        self.now=timezone.now()
        self.staff_account=Account.objects.create(is_active=True)
        EmailIdentity.objects.create(account=self.staff_account,email="staff@example.invalid",verified_at=self.now)
        self.staff=StaffAccess.objects.create(account=self.staff_account,status="active")
        self.session=StaffSession.objects.create(staff=self.staff,auth_version=0,access_version=0,
            issued_at=self.now, mfa_verified_at=self.now,last_activity_at=self.now,expires_at=self.now+timedelta(hours=8))
        self.one=create_one_off(slug="one",title="One",starts_at=self.now+timedelta(hours=1),ends_at=self.now+timedelta(hours=2))
        self.two=create_one_off(slug="two",title="Two",starts_at=self.now+timedelta(hours=1),ends_at=self.now+timedelta(hours=2))
    def allowed(self,cap,**kwargs):
        now=kwargs.pop("now",self.now)
        return allows(user_id=self.staff_account.pk,session_id=self.session.pk,capability=cap,now=now,**kwargs)
    def grant(self,cap,**kwargs):
        return PermissionGrant.objects.create(staff=self.staff,capability=cap,valid_from=self.now,**kwargs)

    def test_staff_flag_without_grants_is_denied(self):
        self.assertFalse(self.allowed("content.view"))
    def test_desk_scope_is_exact_and_no_finance(self):
        self.grant("checkin.scan",scope_type="occurrence",occurrence=self.one,valid_until=self.now+timedelta(minutes=10))
        self.assertTrue(self.allowed("checkin.scan",occurrence_id=self.one.pk))
        self.assertFalse(self.allowed("checkin.scan",occurrence_id=self.two.pk))
        self.assertFalse(self.allowed("checkin.scan",event_id=self.two.event_id,occurrence_id=self.one.pk))
        self.assertFalse(self.allowed("finance.view",occurrence_id=self.one.pk))
        self.assertFalse(self.allowed("checkin.scan",occurrence_id=self.one.pk,now=self.now+timedelta(minutes=10)))
    def test_global_desk_rejected_by_database(self):
        with self.assertRaises(IntegrityError),transaction.atomic():
            self.grant("checkin.scan",scope_type="global")
    def test_immediate_revocation_and_version_change(self):
        grant=self.grant("content.view",scope_type="global")
        self.assertTrue(self.allowed("content.view"))
        grant.revoked_at=self.now
        grant.save()
        self.assertFalse(self.allowed("content.view"))
        self.grant("content.view",scope_type="global")
        self.assertTrue(self.allowed("content.view"))
        self.staff.access_version=1
        self.staff.save()
        self.assertFalse(self.allowed("content.view"))
    def test_idle_limit_and_identity_mismatch(self):
        self.grant("finance.export",scope_type="global")
        self.assertTrue(self.allowed("finance.export"))
        self.assertFalse(self.allowed("finance.export",now=self.now+timedelta(minutes=15)))
        self.assertFalse(allows(user_id=self.staff_account.pk+1,session_id=self.session.pk,capability="finance.export",now=self.now))
    def test_unique_provider_identity_no_automatic_merge(self):
        user=Account.objects.create()
        SocialIdentity.objects.create(account=self.staff_account,provider="yandex",subject="one")
        with self.assertRaises(IntegrityError),transaction.atomic():
            SocialIdentity.objects.create(account=user,provider="yandex",subject="one")

@skipUnless(connection.vendor=="postgresql","requires PostgreSQL")
@override_settings(**SANDBOX)
class SignupConcurrencyTests(TransactionTestCase):
    def test_concurrent_verified_claims_unique(self):
        mail.get_connection()
        flow1,flow2=uuid4(),uuid4()
        c1=issue_signup("race@example.invalid",flow_id=flow1)
        code1=re.search(r"\b[0-9]{6}\b",mail.outbox[-1].body).group()
        c2=issue_signup("race@example.invalid",flow_id=flow2)
        code2=re.search(r"\b[0-9]{6}\b",mail.outbox[-1].body).group()
        self.assertTrue(verify_signup(c1,flow_id=flow1,code=code1))
        self.assertTrue(verify_signup(c2,flow_id=flow2,code=code2))
        start=Barrier(2)
        def run(cid,flow):
            close_old_connections()
            try:
                start.wait(timeout=10)
                account=complete_signup(cid,flow_id=flow,password=PASS)
                return account is not None
            finally: close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(run,cid,flow) for cid,flow in [(c1,flow1),(c2,flow2)]]
            results=[f.result(timeout=15) for f in futures]
        self.assertEqual(results.count(True),1)
        self.assertEqual(Account.objects.count(),1)

class PasswordHashConfigurationTests(TestCase):
    def test_argon2_hash(self):
        from django.contrib.auth.hashers import make_password,check_password
        encoded=make_password("Synthetic long passphrase for test only 123!")
        self.assertTrue(encoded.startswith("argon2$argon2id$"))
        self.assertTrue(check_password("Synthetic long passphrase for test only 123!",encoded))
        self.assertFalse(check_password("different",encoded))
