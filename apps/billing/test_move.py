from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import PermissionGrant
from apps.accounts.tests import SANDBOX
from apps.events import exceptions
from apps.events.models import EventAudit
from apps.registration.models import Ticket
from . import settlement, test_settlement


@override_settings(**SANDBOX, ENABLE_REGISTRATION_SANDBOX=True, ENABLE_FINANCE_SANDBOX=True)
class PaidMove(TransactionTestCase):
    rate = test_settlement.SettlementTests.rate
    intent = test_settlement.SettlementTests.intent

    def setUp(self):
        test_settlement.SettlementTests.setUp(self)
        self.event = self.meeting.event
        self.event.online_description = "Тест"
        self.event.save()
        for cap in ("event.manage", "event.publish"):
            PermissionGrant.objects.create(staff=self.staff, capability=cap, scope_type="event",
                                           event=self.event, valid_from=self.now)

    def review(self, hours=1, action="move"):
        start = self.meeting.effective_start_at + timedelta(hours=hours)
        return exceptions.review(self.key, self.event, exceptions.reference(self.meeting),
                                 action, start, start + timedelta(hours=1))[0]

    def settle(self):
        settlement.simulate(self.pk, "success")
        settlement.check(self.pk)
        self.event.refresh_from_db()
        self.meeting.refresh_from_db()

    def test_pending_window_and_scan(self):
        with self.assertRaisesMessage(ValidationError, "сверку"):
            self.review()
        self.settle()
        with self.assertRaises(ValidationError):
            self.review(action="cancel")
        with self.assertRaisesMessage(ValidationError, "сроки"):
            self.review(25)
        token = self.review()
        Ticket.objects.update(checked_at=timezone.now(), checked_by=self.staff.account.public_id)
        with self.assertRaisesMessage(ValidationError, "допуска"):
            exceptions.apply(self.key, token, self.event.pk)

    def test_revocation(self):
        self.settle()
        token = self.review()
        PermissionGrant.objects.filter(capability="registration.manage").update(revoked_at=timezone.now())
        with self.assertRaises(PermissionDenied):
            exceptions.apply(self.key, token, self.event.pk)

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_two_confirmations(self):
        self.settle()
        old = Ticket.objects.get()
        tokens = [self.review(1), self.review(2)]
        barrier = Barrier(2)

        def apply(token):
            try:
                barrier.wait(timeout=10)
                exceptions.apply(self.key, token, self.event.pk)
                return True
            except ValidationError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(apply, tokens), [True, False])
        self.assertEqual(EventAudit.objects.filter(action="move").count(), 1)
        ticket = Ticket.objects.get()
        self.assertEqual((ticket.number, ticket.token_digest), (old.number, old.token_digest))

    def test_move_notifications(self):
        from . import notifications
        from .models import DeliveryIntent
        from django.db import transaction
        self.settle()
        row = exceptions.apply(self.key, self.review(), self.event.pk)
        notifications.enqueue_move(row)
        notice = DeliveryIntent.objects.get(revision=row.revision)
        self.assertEqual(DeliveryIntent.objects.count(), 2)
        with transaction.atomic():
            notifications.simulate(notice.job, timezone.now())
        notice.refresh_from_db()
        self.assertIsNotNone(notice.simulated_at)
        self.assertIn("Изменились условия", notifications.render_confirmation(moved=True)[0])

    def test_roster_scope(self):
        from apps.registration.models import RosterRead
        self.settle()
        url = f"/staff/admission/{self.meeting.public_id}/participants/"
        self.assertEqual(self.client.get(url, secure=True).status_code, 403)
        self.assertFalse(RosterRead.objects.exists())
        grant = PermissionGrant.objects.create(staff=self.staff, capability="registration.view",
            scope_type="event", event=self.event, valid_from=self.now)
        response = self.client.get(url, secure=True)
        ticket = Ticket.objects.get()
        self.assertContains(response, ticket.number)
        self.assertNotContains(response, ticket.token_digest)
        self.assertNotContains(response, "guest@example.invalid")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(RosterRead.objects.get().shown, 1)
        grant.revoked_at = timezone.now()
        grant.save()
        self.assertEqual(self.client.get(url, secure=True).status_code, 403)
