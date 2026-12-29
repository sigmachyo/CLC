from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection, close_old_connections
from django.test import TransactionTestCase, override_settings, Client
from apps.accounts.tests import SANDBOX, PASS
from apps.registration import services, account_checkout
from apps.registration.models import AccountBooking, Booking, GuestProof, Ticket
from . import test_profile_fill, checkout, settlement
from .models import Order


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class AccountCheckout(TransactionTestCase):
    rate=test_profile_fill.ProfileFillTests.rate
    people={"person-0-first_name":"Тест","person-0-last_name":"Пример"}
    history="/profile/bookings/"

    def setUp(self):
        test_profile_fill.ProfileFillTests.setUp(self)

    def signin(self):
        client=Client()
        self.assertEqual(client.post("/accounts/login/",dict(email=self.email,password=PASS),secure=True).status_code,302)
        return client

    def begin(self):
        self.member=self.signin()
        self.assertContains(self.member.get(self.path,secure=True),"Продолжить с аккаунтом")
        response=self.member.post(self.path,dict(quantity=1,checkout_mode="account",email="other@example.invalid"),secure=True)
        self.assertEqual(response.status_code,302)
        self.assertEqual(GuestProof.objects.get().email,self.email)
        self.assertFalse(mail.outbox)
        return response.url

    def test_free(self):
        self.meeting.event.registration_mode="free"
        self.meeting.event.save()
        url=self.begin()
        response=self.member.post(url,dict(self.people,consent=services.TERMS),secure=True)
        self.assertEqual(response.status_code,302)
        self.assertEqual(AccountBooking.objects.get().account,self.actor)
        fresh=self.signin()
        self.assertContains(fresh.get(self.history,secure=True),response.url)
        self.assertEqual(fresh.get(response.url,secure=True).status_code,200)
        self.assertEqual(Client().get(response.url,secure=True).status_code,404)

    def test_paid(self):
        rate=self.rate()
        url=self.begin()
        quote=self.member.post(url,{**self.people,"person-0-rate":rate.pk},secure=True).context["quote"]
        data=dict(quote=quote,consent=checkout.TERMS)
        result=self.member.post(url,data,secure=True)
        self.assertEqual(self.member.post(url,data,secure=True).url,result.url)
        order=Order.objects.get()
        self.assertEqual(order.account,self.actor)
        fresh=self.signin()
        self.assertContains(fresh.get(self.history,secure=True),result.url)
        self.assertContains(fresh.get(self.path,secure=True),result.url)
        self.assertNotContains(Client().get(self.path,secure=True),result.url)
        self.policy.__class__.objects.filter(pk=self.policy.pk).update(capacity=1)
        self.assertContains(fresh.get(self.path,secure=True),result.url,status_code=409)
        self.assertEqual(fresh.get(result.url,secure=True).status_code,200)
        self.assertEqual(Client().get(result.url,secure=True).status_code,404)
        self.assertFalse(Ticket.objects.exists())
        settlement.simulate(order.attempt.pk,"success")
        settlement.check(order.attempt.pk)
        booking=Booking.objects.get()
        receipt=f"/join/receipt/{booking.pk}/"
        self.assertContains(fresh.get(self.history,secure=True),receipt)
        self.assertContains(fresh.get(receipt,secure=True),"Мои билеты и заказы")
        self.assertNotContains(fresh.get(receipt,secure=True),"Доступ на этом устройстве до")
        self.assertEqual(fresh.get(f"/tickets/{Ticket.objects.get().pk}/1.png",secure=True).status_code,200)
        self.assertEqual(fresh.post("/profile/delete/",{"password":PASS,"confirm":"on"},secure=True).status_code,302)
        order.refresh_from_db()
        self.assertIsNone(order.account_id)
        self.assertEqual(order.booking_id,booking.pk)
        self.assertEqual(Ticket.objects.count(),1)

    def test_stale_identity(self):
        rate=self.rate()
        browser=uuid4()
        proof=account_checkout.begin(self.policy,browser,self.actor,1)
        people=[dict(rate=rate.pk,first_name="Тест",last_name="Пример")]
        _,token=checkout.review(proof.pk,browser,people,"",account=self.actor)
        with self.assertRaises(PermissionDenied):
            checkout.place(proof.pk,browser,token,checkout.TERMS)
        self.actor.emails.update(email="changed@example.invalid")
        with self.assertRaises(PermissionDenied):
            checkout.place(proof.pk,browser,token,checkout.TERMS,account=self.actor)
        self.assertFalse(Order.objects.exists())

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_concurrent_submission(self):
        rate=self.rate()
        browser=uuid4()
        proof=account_checkout.begin(self.policy,browser,self.actor,1)
        _,token=checkout.review(proof.pk,browser,[dict(rate=rate.pk,first_name="Тест",last_name="Пример")],"",account=self.actor)
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return checkout.place(proof.pk,browser,token,checkout.TERMS,account=self.actor).pk
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(len(set(pool.map(run,range(2)))),1)
        self.assertEqual(Order.objects.count(),1)

    def test_account_deleted_while_payment_pending(self):
        rate=self.rate()
        url=self.begin()
        quote=self.member.post(url,{**self.people,"person-0-rate":rate.pk},secure=True).context["quote"]
        result=self.member.post(url,dict(quote=quote,consent=checkout.TERMS),secure=True)
        order=Order.objects.get()
        self.assertEqual(self.member.post("/profile/delete/",{"password":PASS,"confirm":"on"},secure=True).status_code,302)
        self.assertFalse(GuestProof.objects.exists())
        self.assertEqual(self.member.get(result.url,secure=True).status_code,404)
        settlement.simulate(order.attempt.pk,"success")
        self.assertEqual(settlement.check(order.attempt.pk),"success")
        order.refresh_from_db()
        self.assertIsNone(order.account_id)
        self.assertEqual(order.booking.email,self.email)
        self.assertEqual(Ticket.objects.count(),1)
        self.assertFalse(AccountBooking.objects.exists())

    def test_other_member_cannot_open_an_order(self):
        from apps.accounts.models import Account, EmailIdentity
        from django.utils import timezone
        rate=self.rate()
        url=self.begin()
        quote=self.member.post(url,{**self.people,"person-0-rate":rate.pk},secure=True).context["quote"]
        result=self.member.post(url,dict(quote=quote,consent=checkout.TERMS),secure=True)
        other=Account.objects.create(is_active=True)
        other.set_password(PASS)
        other.save()
        self.email="other@example.invalid"
        EmailIdentity.objects.create(account=other,email=self.email,verified_at=timezone.now())
        stranger=self.signin()
        self.assertEqual(stranger.get(result.url,secure=True).status_code,404)
        self.assertNotContains(stranger.get(self.history,secure=True),result.url)

    def test_explicit_repeat_paid(self):
        rate = self.rate()
        url = self.begin()
        data = {**self.people, "person-0-rate":rate.pk}
        first = self.member.post(url, data, secure=True)
        self.assertNotContains(first, "Возможна повторная запись")
        submit = dict(quote=first.context["quote"], consent=checkout.TERMS)
        order_url = self.member.post(url, submit, secure=True).url
        self.assertEqual(self.member.post(url, submit, secure=True).url, order_url)
        next_url = self.member.post(self.path, dict(quantity=1,checkout_mode="account"), secure=True).url
        self.assertNotEqual(url, next_url)
        warning = self.member.post(next_url, data, secure=True)
        self.assertContains(warning, "Возможна повторная запись")
        other = self.member.post(next_url, {**data,"person-0-first_name":"Другой"}, secure=True)
        self.assertNotContains(other, "Возможна повторная запись")
        order = Order.objects.get()
        settlement.simulate(order.attempt.pk, "success")
        settlement.check(order.attempt.pk)
        warning = self.member.post(next_url, data, secure=True)
        self.assertContains(warning, "Возможна повторная запись")
        submit["quote"] = warning.context["quote"]
        self.assertNotEqual(self.member.post(next_url, submit, secure=True).url, order_url)
        self.assertEqual(Order.objects.count(), 2)

    def test_free_same_name_warning(self):
        self.meeting.event.registration_mode = "free"
        self.meeting.event.save()
        url = self.begin()
        data = dict(self.people, consent=services.TERMS)
        first = self.member.post(url, data, secure=True)
        self.assertContains(self.member.get(first.url, secure=True), "Оформить ещё одну запись")
        other = self.member.post(self.path, dict(quantity=1,checkout_mode="account"), secure=True).url
        self.assertContains(self.member.post(other, data, secure=True), "Возможна повторная запись")
        self.assertEqual(Booking.objects.count(), 1)
        data["repeat"] = "yes"
        second = self.member.post(other, data, secure=True)
        self.assertNotEqual(first.url, second.url)
        self.assertEqual(self.member.post(other, data, secure=True).url, second.url)
        self.assertEqual(Booking.objects.count(), 2)

    def test_inaccessible_participant_not_disclosed(self):
        from django.contrib.auth.models import AnonymousUser
        from apps.registration.repeats import possible_duplicate
        self.meeting.event.registration_mode = "free"
        self.meeting.event.save()
        url = self.begin()
        self.member.post(url, dict(self.people, consent=services.TERMS), secure=True)
        proof = GuestProof.objects.get()
        person = dict(first_name="Тест", last_name="Пример")
        self.assertFalse(possible_duplicate(proof, [person], uuid4(), AnonymousUser()))
        self.assertTrue(possible_duplicate(proof, [person, person], uuid4(), AnonymousUser()))
