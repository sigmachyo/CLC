from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, close_old_connections
from django.test import TransactionTestCase,override_settings
from django.utils import timezone

from apps.accounts.models import PermissionGrant
from apps.accounts.tests import SANDBOX
from apps.content import test_cms
from apps.events.services import create_one_off
from apps.registration.services import configure
from . import pricing
from .models import Rate,PricingAudit,Promotion


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class PricingTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        self.now=timezone.now().replace(microsecond=0)
        self.meeting=create_one_off(slug="paid",title="Тест платного участия",status="published",
            registration_mode="paid",starts_at=self.now+timedelta(days=2),ends_at=self.now+timedelta(days=3))
        for cap in ("registration.manage","pricing.manage"):
            PermissionGrant.objects.create(staff=self.staff,capability=cap,scope_type="event",
                event=self.meeting.event,valid_from=self.now)
        self.conditions=dict(enabled=True,named=True,capacity=4,per_booking=3,
            opens_at=self.now-timedelta(hours=2),closes_at=self.now+timedelta(hours=2),
            ticketed=True,checkin_start=self.now+timedelta(days=1),checkin_end=self.now+timedelta(days=3))
        self.policy=configure(self.key,self.meeting,0,**self.conditions)
        self.url=f"/staff/pricing/{self.meeting.public_id}/"
        self.common=dict(starts=timezone.localtime(self.now-timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            ends=timezone.localtime(self.now+timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),enabled="on",confirm="on",revision=0)
        self.data=dict(self.common,title="Основной",amount="100.05",position=1)

    def rate(self,**kwargs):
        return pricing.update(self.key,self.policy,"rate",0,dict(self.data,**kwargs))

    def test_ssr_rounding_and_scope(self):
        self.assertContains(self.client.get(self.url,secure=True),"Добавить тариф")
        self.assertEqual(self.client.post(self.url+"rate/0/",self.data,secure=True).status_code,302)
        rate=Rate.objects.get()
        self.assertEqual(rate.amount,10005)
        promo=dict(self.common,code="promo",rates=[rate.pk],percent=10)
        self.assertEqual(self.client.post(self.url+"promo/0/",promo,secure=True).status_code,302)
        self.assertEqual(Promotion.objects.get().code,"PROMO")
        self.assertEqual(pricing.price(self.policy,[rate.pk],"promo")[0]["total"],9004)
        PermissionGrant.objects.filter(capability="pricing.manage").delete()
        self.assertEqual(self.client.get(self.url,secure=True).status_code,403)
        with self.assertRaises(PermissionDenied):
            self.rate(title="Другой")

    def test_early_and_discount(self):
        rate=self.rate(early_amount="50.10",early_start=self.common["starts"],early_end=self.now+timedelta(minutes=10))
        second=self.rate(title="Гость")
        data=dict(self.common,code="test",rates=[rate.pk,second.pk],discount="200")
        pricing.update(self.key,self.policy,"promo",0,data)
        with self.assertRaises(ValidationError):
            pricing.price(self.policy,[rate.pk],"test")
        quote=pricing.price(self.policy,[rate.pk,second.pk],"test")
        self.assertEqual([x["total"] for x in quote],[5010,0])
        self.assertEqual(pricing.price(self.policy,[rate.pk],"test",now=rate.early_end)[0]["total"],0)
        for kwargs in (dict(early_amount=1),dict(amount="-5"),dict(quota=0)):
            with self.assertRaises(ValidationError):
                self.rate(title="Некорректный",**kwargs)
        with self.assertRaises(ValidationError):
            pricing.price(self.policy,[second.pk],now=second.ends)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_parallel_price_update(self):
        rate=self.rate()
        barrier=Barrier(2)
        def run(amount):
            try:
                barrier.wait(timeout=5)
                return pricing.update(self.key,self.policy,"rate",rate.pk,dict(self.data,amount=amount,revision=1))
            except ValidationError:
                return None
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,["1","2"])),1)
        self.assertEqual(PricingAudit.objects.get(version=2).before["amount"],10005)
