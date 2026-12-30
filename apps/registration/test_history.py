from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID

from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection,close_old_connections
from django.test import Client,TransactionTestCase,override_settings, skipUnlessDBFeature
from django.utils import timezone

from apps.accounts.models import Account,EmailIdentity
from apps.accounts.tests import SANDBOX,PASS
from . import recovery,test_tickets
from .models import AccountBooking,Recovery,Ticket


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class HistoryTests(TransactionTestCase):
    proof=test_tickets.TicketTests.proof

    def setUp(self):
        test_tickets.TicketTests.setUp(self)
        self.actor=Account.objects.create(is_active=True)
        EmailIdentity.objects.create(account=self.actor,email=self.email,verified_at=self.now)
        self.member=self.signin()
        self.path="/profile/bookings/"
        self.receipt=f"/join/receipt/{self.booking.pk}/"

    def signin(self):
        client=Client()
        client.force_login(self.actor,backend="apps.accounts.backends.SandboxEmailBackend")
        session=client.session
        session["kclc_issued_at"]=int(self.now.timestamp())
        session["kclc_auth_version"]=self.actor.auth_version
        session.save()
        return client

    def recover(self):
        response=self.member.post("/tickets/",{"email":self.email},secure=True)
        self.member.post(response.url,{"code":mail.outbox[-1].body.split()[-1]},secure=True)
        self.assertContains(self.member.get(response.url,secure=True),"Добавить в мой кабинет")
        self.challenge=Recovery.objects.get().pk
        self.link=f"{self.path}{self.booking.pk}/link/{self.challenge}/"
        self.device=UUID(self.member.session["guest_browser"])

    def test_explicit_and_lifetime(self):
        self.assertNotContains(self.member.get(self.path,secure=True),self.meeting.event.title)
        self.assertNotContains(self.member.get("/profile/", secure=True), self.receipt)
        self.assertEqual(self.member.get(self.base,secure=True).status_code,404)
        self.recover()
        self.assertFalse(AccountBooking.objects.exists())
        self.assertEqual(self.signin().post(self.link,{"confirm":"yes"},secure=True).status_code,403)
        self.assertEqual(self.member.get(self.link,secure=True).status_code,405)
        for _ in range(2):
            self.assertEqual(self.member.post(self.link,{"confirm":"yes"},secure=True).status_code,302)
        self.assertEqual(AccountBooking.objects.count(),1)
        Recovery.objects.all().delete()
        fresh=self.signin()
        self.assertContains(fresh.get(self.path,secure=True),self.receipt)
        self.assertContains(fresh.get("/profile/", secure=True), self.receipt)
        for path in (self.receipt,self.base,self.base+"1.png",self.base+"1.pdf"):
            self.assertEqual(fresh.get(path,secure=True).status_code,200)
        self.actor.set_password(PASS)
        self.actor.save()
        owner=self.signin()
        self.assertContains(owner.get("/profile/delete/",secure=True),"билеты и заказы сохранятся")
        self.assertEqual(owner.post("/profile/delete/",{"password":PASS,"confirm":"on"},secure=True).status_code,302)
        self.assertFalse(Account.objects.filter(pk=self.actor.pk).exists())
        self.assertFalse(AccountBooking.objects.exists())
        self.assertEqual(Ticket.objects.count(),2)
        self.assertEqual(fresh.get(self.base,secure=True).status_code,404)

    def test_cancelled_participants_do_not_show_on_the_dashboard(self):
        AccountBooking.objects.create(account=self.actor, booking=self.booking, verified_at=self.now)
        self.booking.participants.update(cancelled_at=self.now)
        self.assertNotContains(self.member.get("/profile/", secure=True), self.receipt)
        self.assertContains(self.member.get(self.path, secure=True), self.receipt)

    def test_expiry_and_wrong_account(self):
        self.recover()
        other=Account.objects.create(is_active=True)
        EmailIdentity.objects.create(account=other,email="other@example.invalid",verified_at=self.now)
        with self.assertRaises(PermissionDenied):
            recovery.link(other,self.device,self.booking.pk,self.challenge)
        Recovery.objects.update(expires_at=self.now-timedelta(seconds=1))
        self.assertEqual(self.member.post(self.link,{"confirm":"yes"},secure=True).status_code,403)

    @skipUnlessDBFeature("has_select_for_update")
    def test_racing_links(self):
        self.recover()
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return recovery.link(self.actor,self.device,self.booking.pk,self.challenge).pk
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(len(set(pool.map(run,range(2)))),1)
        self.assertEqual(AccountBooking.objects.count(),1)
