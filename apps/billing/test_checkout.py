from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

from django.core import mail
from django.core.exceptions import ValidationError
from django.db import connection,close_old_connections
from django.test import TransactionTestCase,override_settings,Client, skipUnlessDBFeature
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.registration import services
from apps.registration.models import Booking,Ticket
from . import tests,checkout,pricing
from .models import Order,Attempt


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class CheckoutTests(TransactionTestCase):
    setUp=tests.PricingTests.setUp
    rate=tests.PricingTests.rate

    def intent(self,rate,code=""):
        browser=uuid4()
        pk=services.request_code(self.policy,browser,"guest@example.invalid",1)
        self.assertTrue(services.verify(pk,browser,mail.outbox[-1].body.split()[-1]))
        person=dict(rate=rate.pk,first_name="Тест",last_name="Пример")
        _,quote=checkout.review(pk,browser,[person],code)
        return pk,browser,quote,checkout.TERMS

    def test_public_page_reflects_capacity_and_closed_registration(self):
        self.policy.capacity = 1
        self.policy.save(update_fields=["capacity"])
        checkout.place(*self.intent(self.rate()))
        path = "/events/paid/"
        self.assertContains(self.client.get(path, secure=True), "Свободных мест нет.")
        self.policy.closes_at = timezone.now() - timedelta(minutes=1)
        self.policy.save(update_fields=["closes_at"])
        page = self.client.get(path, secure=True)
        self.assertContains(page, "Регистрация завершена.")
        self.assertNotContains(page, "Оформить тестовый заказ")

    def test_change_price_and_repeat(self):
        rate=self.rate()
        first=self.intent(rate)
        pricing.update(self.key,self.policy,"rate",rate.pk,dict(self.data,revision=1,amount="80.05"))
        with self.assertRaises(ValidationError):
            checkout.place(*first)
        second=self.intent(rate)
        order=checkout.place(*second)
        self.assertEqual(order.amount,8005)
        self.assertTrue(order.reserved)
        self.assertEqual(checkout.place(*second).pk,order.pk)
        self.assertEqual(Attempt.objects.count(),1)
        self.assertFalse(Booking.objects.exists())
        self.assertFalse(Ticket.objects.exists())
        with self.assertRaises(ValidationError):
            services.complete(first[0],first[1],[{}],consent=services.TERMS)

    def test_zero_and_owner(self):
        rate=self.rate(amount="0")
        guest=Client()
        result=guest.post(f"/join/{self.meeting.public_id}/",dict(email="guest@example.invalid",quantity=1),secure=True)
        proof=guest.post(result.url,dict(code=mail.outbox[-1].body.split()[-1]),secure=True)
        self.assertContains(guest.get(proof.url,secure=True),"Рассчитать стоимость")
        post={"person-0-first_name":"Тест","person-0-last_name":"Пример","person-0-rate":rate.pk}
        page=guest.post(proof.url,post,secure=True)
        self.assertContains(page,"Итого 0,00")
        result=guest.post(proof.url,dict(quote=page.context["quote"],consent=checkout.TERMS),secure=True)
        self.assertContains(guest.get(result.url,secure=True),"Регистрация подтверждена")
        self.assertEqual(Client().get(result.url,secure=True).status_code,404)
        self.assertFalse(Attempt.objects.exists())
        self.assertEqual(Ticket.objects.count(),1)
        ticket=Ticket.objects.get()
        self.assertEqual(guest.get(f"/tickets/{ticket.pk}/1.png",secure=True).status_code,200)
        self.assertContains(guest.get(f"/tickets/{ticket.pk}/",secure=True),rate.title)

    @skipUnlessDBFeature("has_select_for_update")
    def test_last_discount(self):
        rate=self.rate()
        pricing.update(self.key,self.policy,"promo",0,dict(self.common,code="ONE",rates=[rate.pk],percent=10,quota=1))
        intents=[self.intent(rate,"one"),self.intent(rate,"one")]
        barrier=Barrier(2)
        def run(intent):
            try:
                barrier.wait(timeout=5)
                return checkout.place(*intent)
            except ValidationError:
                return None
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,intents)),1)
        self.assertEqual(Order.objects.count(),1)
        self.assertEqual(checkout.reserved_count(self.policy),1)
