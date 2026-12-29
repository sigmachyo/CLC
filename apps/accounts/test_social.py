import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.db import connection, connections
from django.test import TransactionTestCase, override_settings, Client
from django.utils import timezone

from . import social
from .models import Account, EmailIdentity, SocialFlow, SocialIdentity, SecurityEvent, StaffAccess
from .tests import SANDBOX, PASS


@override_settings(**SANDBOX)
class SocialSandbox(TransactionTestCase):
    def setUp(self):
        self.issuers = {name:(secrets.token_urlsafe(32),f"synthetic:{uuid4()}")
                        for name in SocialIdentity.Provider.values}
        self.enterContext(override_settings(SOCIAL_TEST_ISSUERS=self.issuers))

    def local(self):
        actor = Account(is_active=True)
        actor.set_password(PASS)
        actor.save()
        EmailIdentity.objects.create(account=actor, email="member@example.invalid", verified_at=timezone.now())
        self.client.post("/accounts/login/", {"email":"member@example.invalid","password":PASS}, secure=True)
        return actor

    def begin(self, name, action="login", password=""):
        response = self.client.post(f"/accounts/social/{name}/", dict(action=action,password=password), secure=True)
        self.assertEqual(response.status_code, 200)
        return response.context["state"]

    def complete(self, name, state, client=None, assertion=None):
        data = dict(state=state, assertion=assertion if assertion is not None else self.issuers[name][0],
                    subject="attacker-input", email="member@example.invalid", action="delete")
        return (client or self.client).post(f"/accounts/social/{name}/confirm/", data, secure=True)

    def test_creation_login_and_erasure_without_email(self):
        for name in self.issuers:
            with self.subTest(provider=name):
                self.client = Client()
                state = self.begin(name)
                self.assertRedirects(self.complete(name,state),"/account/",fetch_redirect_response=False)
                actor = Account.objects.get()
                self.assertFalse(actor.has_usable_password())
                self.assertFalse(actor.emails.exists())
                self.assertEqual(actor.social_identities.get().subject, self.issuers[name][1])
                self.assertEqual(self.complete(name,state).status_code,400)
                self.assertEqual(self.client.post(f"/accounts/social/{name}/",{"action":"unlink"},secure=True).status_code,400)
                self.client = Client()
                self.assertEqual(self.complete(name,self.begin(name)).status_code,302)
                self.assertEqual(Account.objects.get().pk,actor.pk)
                self.assertEqual(self.complete(name,self.begin(name,"delete")).status_code,302)
                self.assertFalse(Account.objects.exists())
                self.assertFalse(SocialIdentity.objects.exists())

    def test_no_merge_and_recheck(self):
        owner = self.local()
        browser = self.client
        self.client = Client()
        self.assertEqual(self.complete("vk",self.begin("vk")).status_code,302)
        self.assertEqual(Account.objects.count(),2)
        self.client = browser
        self.assertEqual(self.complete("vk",self.begin("vk","link",PASS)).status_code,400)
        self.assertFalse(owner.social_identities.exists())
        self.assertEqual(self.client.post("/accounts/social/yandex/",
            dict(action="link",password="invalid"),secure=True).status_code,400)
        self.assertEqual(self.complete("yandex",self.begin("yandex","link",PASS)).status_code,302)
        self.assertEqual(owner.social_identities.count(),1)
        self.assertEqual(self.complete("yandex",self.begin("yandex","unlink",PASS)).status_code,302)
        self.assertFalse(owner.social_identities.exists())
        owner.refresh_from_db()
        self.assertEqual(owner.auth_version,2)
        self.assertEqual(SecurityEvent.objects.filter(subject=owner.public_id,action__startswith="social.").count(),3)

    def test_wrong_session_issuer_expiry_and_denial(self):
        state = self.begin("vk")
        self.assertEqual(self.complete("vk", state, client=Client()).status_code,400)
        self.assertEqual(self.complete("yandex", state).status_code,400)
        self.assertEqual(self.complete("vk", state, assertion="bad").status_code,400)
        self.assertEqual(self.complete("vk", state).status_code,400)
        state = self.begin("vk")
        SocialFlow.objects.update(expires_at=timezone.now())
        self.assertEqual(self.complete("vk", state).status_code,400)
        self.assertFalse(Account.objects.exists())
        self.assertEqual(Client(enforce_csrf_checks=True).post("/accounts/social/vk/",secure=True).status_code,403)
        self.assertEqual(self.client.post("/accounts/social/vk/",secure=False).status_code,404)
        self.assertEqual(self.client.post("/accounts/social/vk/",secure=True,REMOTE_ADDR="192.0.2.1").status_code,404)
        with override_settings(SOCIAL_TEST_ISSUERS={}):
            self.assertEqual(self.client.post("/accounts/social/vk/",secure=True).status_code,404)

    def test_staff_and_revoked(self):
        owner = self.local()
        state = self.begin("vk","link",PASS)
        StaffAccess.objects.create(account=owner)
        self.assertEqual(self.complete("vk",state).status_code,400)
        self.assertFalse(SocialIdentity.objects.exists())

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_one_subject_two_confirmations(self):
        barrier = Barrier(2)
        def run(_):
            try:
                browser = str(uuid4())
                state = social.begin("vk","login",browser,None)
                barrier.wait(timeout=10)
                return social.complete("vk",state,browser,None,self.issuers["vk"][0])
            finally:
                connections.close_all()
        with ThreadPoolExecutor(2) as pool:
            actors = list(pool.map(run,range(2)))
        self.assertEqual(Account.objects.count(),1)
        self.assertEqual(SocialIdentity.objects.count(),1)
        self.assertEqual({a.pk for a in actors if a}, {Account.objects.get().pk})

    def test_auth_version_and_disabled_subject(self):
        actor = self.local()
        state = self.begin("vk", "link", PASS)
        Account.objects.filter(pk=actor.pk).update(auth_version=1)
        self.assertEqual(self.complete("vk",state).status_code,400)
        self.assertFalse(SocialIdentity.objects.exists())
        SocialIdentity.objects.create(account=actor,provider="vk",subject=self.issuers["vk"][1])
        Account.objects.filter(pk=actor.pk).update(is_active=False)
        self.client = Client()
        self.assertEqual(self.complete("vk",self.begin("vk")).status_code,400)
        self.assertEqual(Account.objects.count(),1)

    def test_login_forms_and_cleanup(self):
        from .verification import cleanup_expired_proofs
        login = self.client.get("/accounts/login/",secure=True)
        self.assertContains(login, "Яндекс ID · симулятор")
        self.assertContains(login, "VK ID · симулятор")
        with override_settings(SOCIAL_TEST_ISSUERS={}):
            self.assertNotContains(self.client.get("/accounts/login/",secure=True),"VK ID")
        self.begin("yandex")
        SocialFlow.objects.update(expires_at=timezone.now())
        cleanup_expired_proofs()
        self.assertFalse(SocialFlow.objects.exists())

    def test_confirm_contact_without_adding_password(self):
        from django.core import mail
        from apps.registration.account_checkout import identity
        self.complete("vk", self.begin("vk"))
        actor = Account.objects.get()
        path = "/account/contact/"
        self.assertContains(self.client.get("/account/",secure=True), path)
        self.assertEqual(self.client.post(path, {"email":"guest@example.invalid"},secure=True).status_code,302)
        code = mail.outbox[-1].body.split()[-1]
        self.assertEqual(self.client.post(path,dict(code=code,assertion="bad"),secure=True).status_code,400)
        self.assertFalse(actor.emails.exists())
        response = self.client.post(path,dict(code=code,assertion=self.issuers["vk"][0]),secure=True)
        self.assertRedirects(response,"/account/",fetch_redirect_response=False)
        actor.refresh_from_db()
        self.assertEqual(identity(actor,lock=False).email,"guest@example.invalid")
        self.assertFalse(actor.has_usable_password())
        self.assertEqual(self.client.get(path,secure=True).status_code,404)
        self.assertEqual(self.complete("vk", self.begin("vk","delete")).status_code,302)
        self.assertFalse(EmailIdentity.objects.exists())

    def test_contact_collision_never_merges(self):
        from django.core import mail
        original = self.local()
        self.client = Client()
        self.complete("yandex", self.begin("yandex"))
        path = "/account/contact/"
        self.client.post(path, {"email":"member@example.invalid"},secure=True)
        code = mail.outbox[-1].body.split()[-1]
        result = self.client.post(path,dict(code=code,assertion=self.issuers["yandex"][0]),secure=True)
        self.assertEqual(result.status_code,400)
        self.assertEqual(EmailIdentity.objects.get().account_id,original.pk)
        self.assertNotEqual(SocialIdentity.objects.get().account_id,original.pk)
