from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.core.exceptions import PermissionDenied,ValidationError
from django.db import connection,close_old_connections
from django.test import TransactionTestCase,override_settings,Client

from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from . import test_tickets,desk,services,tickets
from .models import Booking,TicketAudit


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class DeskTests(TransactionTestCase):
    proof=test_tickets.TicketTests.proof
    def setUp(self):
        test_tickets.TicketTests.setUp(self)
        self.policy=services.configure(self.key,self.meeting,2,**dict(self.conditions,capacity=3),
            ticketed=True,on_site=True,checkin_start=self.policy.checkin_start,checkin_end=self.policy.checkin_end)
        self.base=f"/staff/desk/{self.meeting.public_id}/"
        for cap in ("desk.register","checkin.lookup","checkin.correct"):
            PermissionGrant.objects.create(staff=self.staff,capability=cap,scope_type="occurrence",
                occurrence=self.meeting,valid_from=self.now,valid_until=self.now+timedelta(hours=1))

    def test_issue_without_contact(self):
        url=self.base+"new/"
        self.assertContains(self.client.get(url,secure=True),"Без почты")
        data=dict(quantity=1,operation=uuid4(),version=3)
        self.assertContains(self.client.post(url,data,secure=True),"Оформить билеты")
        data.update(step="confirm",consent=services.TERMS)
        response=self.client.post(url,data,secure=True)
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.client.post(url,data,secure=True).url,response.url)
        item=Booking.objects.get(channel="desk")
        self.assertFalse(item.email or item.verified_at or item.owner_digest)
        self.assertEqual(item.staff_actor,self.staff.account.public_id)
        ticket=item.participants.get().ticket
        self.assertContains(self.client.get(response.url,secure=True),ticket.number)
        path=response.url+str(ticket.pk)+".pdf"
        self.assertEqual(self.client.get(path,secure=True).status_code,200)
        self.assertNotEqual(Client().get(path,secure=True).status_code,200)
        self.assertEqual(self.guest.get(f"/join/receipt/{item.pk}/",secure=True).status_code,404)
        self.assertEqual(services.active_count(self.policy),3)

    def test_search_and_correct(self):
        tickets.scan(self.key,self.meeting,self.token)
        result=self.client.post(self.base+"lookup/",dict(text=self.ticket.number),secure=True)
        self.assertContains(result,"Исправить отметку")
        self.assertNotContains(result,self.email)
        self.assertNotContains(result,self.token)
        with self.assertRaises(ValidationError):
            desk.correct(self.key,self.meeting,self.ticket.pk,1,"")
        desk.correct(self.key,self.meeting,self.ticket.pk,1,"test_scan")
        with self.assertRaises(ValidationError):
            desk.correct(self.key,self.meeting,self.ticket.pk,1,"test_scan")
        self.assertEqual(tickets.scan(self.key,self.meeting,self.token)[0],"entered")
        self.assertEqual(TicketAudit.objects.filter(ticket=self.ticket,action="enter").count(),2)
        self.assertEqual(TicketAudit.objects.filter(ticket=self.ticket,action="correct").count(),1)

    def test_separate_permissions(self):
        PermissionGrant.objects.filter(capability__in=["desk.register","checkin.lookup","checkin.correct"]).delete()
        with self.assertRaises(PermissionDenied):
            desk.lookup(self.key,self.meeting,self.ticket.number)
        with self.assertRaises(PermissionDenied):
            desk.register(self.key,self.meeting,uuid4(),3,[{}],services.TERMS)
        with self.assertRaises(PermissionDenied):
            desk.correct(self.key,self.meeting,self.ticket.pk,1,"wrong_person")

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_online_and_desk(self):
        pk,browser=self.proof()
        barrier=Barrier(2)
        def run(online):
            try:
                barrier.wait(timeout=5)
                if online:
                    return services.complete(pk,browser,[{}],consent=services.TERMS)
                return desk.register(self.key,self.meeting,uuid4(),3,[{}],services.TERMS)
            except ValidationError:
                return None
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,range(2))),1)
        self.assertEqual(services.active_count(self.policy),3)
