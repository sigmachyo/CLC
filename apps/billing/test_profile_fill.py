from django.core import mail
from django.test import Client,TransactionTestCase,override_settings
from django.utils import timezone
from apps.accounts.tests import SANDBOX,PASS
from apps.accounts.models import Account,EmailIdentity
from apps.registration import services
from apps.registration.models import Booking,AccountBooking
from . import tests
from .models import Order


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True,ENABLE_FINANCE_SANDBOX=True)
class ProfileFillTests(TransactionTestCase):
    rate=tests.PricingTests.rate

    def setUp(self):
        tests.PricingTests.setUp(self)
        self.actor=Account.objects.create(is_active=True,first_name="Лев",last_name="Пробников")
        self.actor.set_password(PASS)
        self.actor.save()
        self.email="fill@example.invalid"
        EmailIdentity.objects.create(account=self.actor,email=self.email,verified_at=timezone.now())
        self.guest=Client()
        self.path=f"/join/{self.meeting.public_id}/"

    def begin(self):
        self.assertContains(self.guest.get(self.path,secure=True),"как гость")
        login=self.guest.post(self.path+"login/?next=https://example.invalid/",dict(email=self.email,password=PASS),secure=True)
        self.assertEqual(login.url,self.path)
        self.assertNotContains(self.guest.get(self.path,secure=True),self.email)
        start=self.guest.post(self.path,dict(quantity=2,use_profile="yes"),secure=True)
        self.assertContains(start,self.email)
        self.assertFalse(mail.outbox)
        first=self.guest.post(self.path,dict(quantity=2,email=self.email),secure=True)
        step=self.guest.post(first.url,dict(code=mail.outbox[-1].body.split()[-1]),secure=True)
        self.assertNotContains(self.guest.get(step.url,secure=True),"Пробников")
        return step.url

    def test_paid(self):
        rate=self.rate()
        url=self.begin()
        data={"person-0-rate":rate.pk,"person-0-first_name":"Макс","person-1-last_name":"Петров",
              "person-1-rate":rate.pk,"code":"ONE","use_profile":"yes"}
        result=self.guest.post(url,data,secure=True)
        self.assertContains(result,"Пробников")
        for value in ("Макс","Петров","ONE"):
            self.assertContains(result,value)
        self.assertNotContains(result,'value="Лев"')
        self.assertFalse(Order.objects.exists())
        self.assertNotIn("quote",result.context)

    def test_account_checkout_prefills_only_the_first_person_without_submitting(self):
        self.rate()
        self.guest.post(self.path + "login/", {"email": self.email, "password": PASS}, secure=True)
        for mode in ("paid", "free"):
            self.meeting.event.registration_mode = mode
            self.meeting.event.save(update_fields=["registration_mode"])
            start = self.guest.post(self.path, {"quantity": 2, "checkout_mode": "account"}, secure=True)
            form = self.guest.get(start.url, secure=True)
            self.assertContains(form, 'value="Лев"', count=1)
            self.assertContains(form, 'value="Пробников"', count=1)
            self.assertIsNone(form.context["people"][1]["first_name"].value())
            self.assertIsNone(form.context["people"][1]["last_name"].value())
            self.assertNotIn("quote", form.context)
        self.assertFalse(Booking.objects.exists())
        self.assertFalse(Order.objects.exists())

    def test_free(self):
        self.meeting.event.registration_mode="free"
        self.meeting.event.save(update_fields=["registration_mode"])
        url=self.begin()
        result=self.guest.post(url,{"use_profile":"yes","consent":services.TERMS},secure=True)
        self.assertContains(result,'value="Лев"',count=1)
        self.assertFalse(Booking.objects.exists())
        response=self.guest.post(url,{"person-0-first_name":"Анна","person-0-last_name":"Пример",
            "person-1-first_name":"Марк","person-1-last_name":"Тест","consent":services.TERMS},secure=True)
        self.assertEqual(response.status_code,302)
        self.actor.refresh_from_db()
        self.assertEqual(self.actor.first_name,"Лев")
        self.assertFalse(AccountBooking.objects.exists())
        self.assertEqual(Booking.objects.get().participants.count(),2)
