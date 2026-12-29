from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections, connection
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import PermissionGrant
from apps.accounts.tests import SANDBOX
from apps.content import test_cms
from apps.events.services import create_one_off
from .models import Booking,GuestProof,Registration,RegistrationAudit
from . import services


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class GuestTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        self.now=timezone.now()
        self.meeting=create_one_off(slug="guest",title="Тестовое событие",status="published",
            registration_mode="free",starts_at=self.now+timedelta(days=2),ends_at=self.now+timedelta(days=3))
        self.grant=PermissionGrant.objects.create(staff=self.staff,capability="registration.manage",
            scope_type="event",event=self.meeting.event,valid_from=self.now)
        self.conditions=dict(enabled=True,named=False,capacity=2,per_booking=2,
                            opens_at=self.now-timedelta(hours=1),closes_at=self.now+timedelta(hours=1))
        self.policy=services.configure(self.key,self.meeting,0,**self.conditions)
        self.start=f"/join/{self.meeting.public_id}/"
        self.manage=f"/staff/admission/{self.meeting.public_id}/"
        self.email="guest@example.invalid"

    def proof(self,count=1):
        browser=uuid4()
        pk=services.request_code(self.policy,browser,self.email,count)
        code=mail.outbox[-1].body.split()[-1]
        self.assertTrue(services.verify(pk,browser,code))
        self.assertFalse(services.verify(pk,browser,code))
        return pk,browser

    def test_party_limit_before_mail(self):
        guest = Client()
        page = guest.get(self.start, secure=True)
        self.assertContains(page, 'max="2"')
        self.assertContains(page, 'aria-current="step">Контакты')
        count = len(mail.outbox)
        invalid = guest.post(self.start, dict(email=self.email, quantity=3), secure=True)
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("quantity", invalid.context["form"].errors)
        self.assertEqual(len(mail.outbox), count)
        self.assertFalse(GuestProof.objects.exists())

    def test_ssr_and_ownership(self):
        self.assertContains(self.client.get(self.manage,secure=True),"Условия бесплатной записи")
        guest=Client()
        self.assertContains(guest.get("/events/guest/",secure=True),self.start)
        result=guest.post(self.start,dict(email=self.email,quantity=2),secure=True)
        self.assertEqual(result.status_code,302)
        code=mail.outbox[-1].body.split()[-1]
        self.assertEqual(Client().post(result.url,dict(code=code),secure=True).status_code,404)
        finish=guest.post(result.url,dict(code=code),secure=True)
        self.assertEqual(finish.status_code,302)
        self.assertNotContains(guest.get(finish.url,secure=True),"person-0-first_name")
        receipt=guest.post(finish.url,dict(consent=services.TERMS),secure=True)
        self.assertEqual(receipt.status_code,302)
        self.assertEqual(guest.post(finish.url,dict(consent=services.TERMS),secure=True).url,receipt.url)
        self.assertEqual(Client().get(receipt.url,secure=True).status_code,404)
        self.assertContains(guest.get(receipt.url,secure=True),"Запись подтверждена",count=2)
        self.assertEqual(guest.get(self.start,secure=True).status_code,409)
        person=Registration.objects.first()
        for _ in range(2):
            self.assertEqual(guest.post(receipt.url,dict(participant=person.pk,confirm="on"),secure=True).status_code,302)
        self.assertEqual(services.active_count(self.policy),1)
        self.assertEqual(RegistrationAudit.objects.filter(action="cancel").count(),1)
        self.assertFalse(GuestProof.objects.get().email)
        self.assertEqual(Booking.objects.count(),1)

    def test_named_and_stale(self):
        pk,browser=self.proof()
        self.policy=services.configure(self.key,self.meeting,1,**dict(self.conditions,named=True))
        with self.assertRaises(ValidationError):
            services.complete(pk,browser,[{}],consent=services.TERMS)
        pk,browser=self.proof()
        with self.assertRaises(ValidationError):
            services.complete(pk,browser,[{}],consent=services.TERMS)
        self.assertFalse(Booking.objects.exists())
        people=[dict(first_name="Пример",last_name="Тестовый")]
        with patch.object(RegistrationAudit.objects,"create",side_effect=RuntimeError),self.assertRaises(RuntimeError):
            services.complete(pk,browser,people,consent=services.TERMS)
        self.assertFalse(Booking.objects.exists())
        item=services.complete(pk,browser,people,consent=services.TERMS)
        self.assertEqual(item.participants.get().first_name,"Пример")
        self.assertEqual(services.complete(pk,browser,people,consent=services.TERMS).pk,item.pk)

    def test_fail_closed(self):
        self.assertEqual(self.client.get(self.start).status_code,404)
        with self.settings(ENABLE_REGISTRATION_SANDBOX=False):
            self.assertEqual(self.client.get(self.start,secure=True).status_code,404)
        browser=uuid4()
        with self.assertRaises(ValidationError):
            services.request_code(self.policy,browser,"test@example.com",1)
        pk=services.request_code(self.policy,browser,self.email,1)
        for _ in range(5):
            self.assertFalse(services.verify(pk,browser,"invalid"))
        self.assertFalse(services.verify(pk,browser,mail.outbox[-1].body.split()[-1]))
        self.grant.delete()
        with self.assertRaises(PermissionDenied):
            services.configure(self.key,self.meeting,1,**self.conditions)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_last_seat(self):
        self.policy=services.configure(self.key,self.meeting,1,**dict(self.conditions,capacity=1))
        proofs=[self.proof(),self.proof()]
        barrier=Barrier(2)
        def run(pair):
            try:
                barrier.wait(timeout=5)
                return services.complete(*pair,[{}],consent=services.TERMS)
            except ValidationError:
                return None
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,proofs)),1)
        self.assertEqual(services.active_count(self.policy),1)
