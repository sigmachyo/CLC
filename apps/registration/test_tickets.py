from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import connection, close_old_connections
from django.test import TransactionTestCase, override_settings, Client
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from . import tests, services,tickets
from .models import Ticket,TicketAudit


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class TicketTests(TransactionTestCase):
    proof=tests.GuestTests.proof

    def setUp(self):
        tests.GuestTests.setUp(self)
        self.policy=services.configure(self.key,self.meeting,1,**self.conditions,ticketed=True,
            checkin_start=self.now-timedelta(minutes=1),checkin_end=self.now+timedelta(days=3))
        pk,self.browser=self.proof(2)
        self.booking=services.complete(pk,self.browser,[{},{}],consent=services.TERMS)
        self.ticket=Ticket.objects.get(participant__position=1)
        self.token=Fernet(settings.TICKET_KEY).decrypt(bytes(self.ticket.encrypted_token)).decode()
        self.scan_grant=PermissionGrant.objects.create(staff=self.staff,capability="checkin.scan",
            scope_type="occurrence",occurrence=self.meeting,valid_from=self.now,valid_until=self.now+timedelta(hours=1))
        self.base=f"/tickets/{self.ticket.pk}/"
        self.guest=Client()
        session=self.guest.session
        session["guest_browser"]=str(self.browser)
        session.save()

    def test_owner_and_rotation(self):
        self.assertEqual(Ticket.objects.count(),2)
        for path in (self.base,self.base+"1.png",self.base+"1.pdf"):
            self.assertEqual(Client().get(path,secure=True).status_code,404)
            response=self.guest.get(path,secure=True)
            self.assertEqual(response.status_code,200)
            self.assertNotIn(self.email.encode(),response.content)
        first=self.guest.get(self.base+"1.png",secure=True).content
        self.assertEqual(first,self.guest.get(self.base+"1.png",secure=True).content)
        self.assertEqual(tickets.scan(self.key,self.meeting,self.ticket.number)[0],"invalid")
        with self.assertRaises(PermissionDenied):
            tickets.rotate(self.ticket.pk,uuid4(),1)
        tickets.rotate(self.ticket.pk,self.browser,1)
        self.assertEqual(tickets.scan(self.key,self.meeting,self.token)[0],"invalid")
        self.assertEqual(self.guest.get(self.base+"1.png",secure=True).status_code,404)
        self.assertNotEqual(first,self.guest.get(self.base+"2.png",secure=True).content)
        self.assertEqual(Ticket.objects.get(pk=self.ticket.pk).number,self.ticket.number)

    def test_scan_and_used(self):
        url=f"/staff/desk/{self.meeting.public_id}/"
        self.assertContains(self.client.get("/staff/desk/",secure=True),self.meeting.event.title)
        current=f"/manage/events/{self.meeting.public_id}/desk/"
        self.assertEqual(self.guest.get(current,secure=True).status_code,403)
        response=self.client.get(current,secure=True)
        self.assertIn("camera=(self)",response["Permissions-Policy"])
        self.assertIn("noindex",response["X-Robots-Tag"])
        result=self.client.post(url,{"code":self.token},secure=True)
        self.assertContains(result,"<h2>Вход отмечен</h2>")
        self.assertNotContains(result,self.email)
        self.assertNotContains(result,self.token)
        self.assertEqual(tickets.scan(self.key,self.meeting,self.token)[0],"used")
        with self.assertRaises(ValidationError):
            services.cancel(self.booking.pk,self.ticket.participant_id,self.browser)
        with self.assertRaises(ValidationError):
            tickets.rotate(self.ticket.pk,self.browser,1)
        self.assertEqual(TicketAudit.objects.filter(action="enter").count(),1)

    def test_cancel_and_close(self):
        services.cancel(self.booking.pk,self.ticket.participant_id,self.browser)
        self.assertEqual(tickets.scan(self.key,self.meeting,self.token)[0],"revoked")
        self.assertEqual(self.guest.get(self.base+"1.pdf",secure=True).status_code,404)
        self.policy.checkin_end=timezone.now()
        self.policy.save()
        self.assertEqual(tickets.scan(self.key,self.meeting,self.token)[0],"closed")
        self.scan_grant.delete()
        with self.assertRaises(PermissionDenied):
            tickets.scan(self.key,self.meeting,self.token)

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_concurrent_scan(self):
        barrier=Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return tickets.scan(self.key,self.meeting,self.token)[0]
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(run,range(2)),["entered","used"])
        self.assertEqual(TicketAudit.objects.filter(action="enter").count(),1)
