from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.core.exceptions import PermissionDenied,ValidationError
from django.db import connection,close_old_connections
from django.test import TransactionTestCase,override_settings,Client
from django.utils import timezone
from webauthn import generate_authentication_options

from apps.content import test_cms
from . import support
from .tests import SANDBOX,PASS
from .models import Account,EmailIdentity,StaffSession,PermissionGrant,SupportAudit


@override_settings(**SANDBOX)
class SupportTests(TransactionTestCase):
    path="/manage/support/"

    def setUp(self):
        test_cms.EditorTests.setUp(self)
        self.target=Account.objects.create(is_active=True,first_name="Не раскрывать")
        self.target.set_password(PASS)
        self.target.save()
        self.address="member@example.invalid"
        EmailIdentity.objects.create(account=self.target,email=self.address,verified_at=timezone.now())

    def grant(self):
        self.staff.factor_type="webauthn"
        self.staff.save(update_fields=["factor_type"])
        StaffSession.objects.filter(pk=self.key).update(method="webauthn")
        return PermissionGrant.objects.create(staff=self.staff,capability="account.support",
            scope_type="global",valid_from=timezone.now())

    def token(self):
        options=generate_authentication_options(rp_id="example.invalid")
        with patch.object(support,"assertion_options",return_value=options):
            return support.lookup(self.key,self.address,"security")["token"]

    def test_exact_lookup(self):
        self.assertEqual(self.client.get(self.path,secure=True).status_code,403)
        self.grant()
        result=self.client.post(self.path,{"email":self.address,"reason":"help"},secure=True)
        self.assertContains(result,"Вход разрешён")
        for value in (self.address,self.target.first_name,self.target.password,"Заблокировать вход"):
            self.assertNotContains(result,value)
        self.assertTrue(support.lookup(self.key,"editor@example.invalid","help")["missing"])
        for _ in range(8):
            support.lookup(self.key,self.address,"help")
        with self.assertRaises(ValidationError):
            support.lookup(self.key,self.address,"help")
        self.assertEqual(SupportAudit.objects.count(),10)

    def test_changed_identity_invalidates_confirmation(self):
        self.grant()
        token=self.token()
        self.target.emails.update(email="changed@example.invalid")
        with patch.object(support,"verify_assertion"),self.assertRaises(PermissionDenied):
            support.confirm(self.key,token,"mock")
        self.assertFalse(SupportAudit.objects.filter(action="block").exists())

    def test_block_revoke_and_unblock(self):
        client=Client()
        self.assertEqual(client.post("/accounts/login/",dict(email=self.address,password=PASS),secure=True).status_code,302)
        grant=self.grant()
        token=self.token()
        with patch.object(support,"verify_assertion"):
            support.confirm(self.key,token,"mock")
            with self.assertRaises(PermissionDenied):
                support.confirm(self.key,token,"mock")
            self.assertEqual(client.get("/profile/",secure=True).status_code,302)
            self.target.refresh_from_db()
            self.assertFalse(self.target.is_active)
            support.confirm(self.key,self.token(),"mock")
            self.target.refresh_from_db()
            self.assertTrue(self.target.is_active)
            self.assertEqual(self.target.auth_version,2)
            self.assertEqual(client.get("/profile/",secure=True).status_code,302)
            token=self.token()
            grant.revoked_at=timezone.now()
            grant.save()
            with self.assertRaises(PermissionDenied):
                support.confirm(self.key,token,"mock")

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_concurrent(self):
        self.grant()
        tokens=[self.token(),self.token()]
        barrier=Barrier(2)
        def run(token):
            try:
                barrier.wait(timeout=5)
                support.confirm(self.key,token,"mock")
                return True
            except PermissionDenied:
                return False
            finally:
                close_old_connections()
        with patch.object(support,"verify_assertion"),ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,tokens)),1)
        self.assertEqual(SupportAudit.objects.filter(action="block").count(),1)
