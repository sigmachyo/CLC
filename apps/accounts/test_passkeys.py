"""Ephemeral ES256 authenticator for the local RP. No keys written to disk."""
import hashlib
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone
from webauthn.helpers import bytes_to_base64url as encode

from . import mfa, passkeys, staff
from .models import Account, EmailIdentity, PermissionGrant, StaffAccess, StaffSession, StaffPasskey
from .tests import SANDBOX, PASS


@override_settings(**SANDBOX)
class PasskeyTests(TransactionTestCase):
    def setUp(self):
        self.address = "passkey@example.invalid"
        self.owner = Account.objects.create(is_active=True)
        self.owner.set_password(PASS)
        self.owner.save()
        EmailIdentity.objects.create(account=self.owner, email=self.address, verified_at=timezone.now())
        self.staff = StaffAccess.objects.create(account=self.owner, factor_type="webauthn")
        PermissionGrant.objects.create(staff=self.staff, capability="content.view",
                                       scope_type="global", valid_from=timezone.now())
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cid = secrets.token_bytes(32)

    def answer(self, options, origin="https://localhost", flags=5, count=1, rp="localhost"):
        create = "user" in options
        client = json.dumps({"type": "webauthn.create" if create else "webauthn.get",
                             "challenge": options["challenge"], "origin": origin}).encode()
        auth = (hashlib.sha256(rp.encode()).digest() + bytes([flags | (64 if create else 0)])
                + (0 if create else count).to_bytes(4, "big"))
        response = {"clientDataJSON": encode(client)}
        if create:
            point = self.key.public_key().public_numbers()
            cose = {1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32, "big"), -3: point.y.to_bytes(32, "big")}
            auth += bytes(16) + len(self.cid).to_bytes(2, "big") + self.cid + cbor2.dumps(cose)
            response["attestationObject"] = encode(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth}))
        else:
            signature = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
            response.update(authenticatorData=encode(auth), signature=encode(signature),
                            userHandle=encode(self.owner.public_id.bytes))
        return json.dumps({"id": encode(self.cid), "rawId": encode(self.cid),
                           "type": "public-key", "response": response})

    def start(self):
        return mfa.begin(self.address, PASS, "local")

    def register(self):
        token, options = self.start()
        self.assertIsNone(mfa.confirm(token, "000000"))
        return passkeys.finish(token, self.answer(options))

    def test_ssr_and_counter(self):
        response = self.client.post("/staff/login/", {"email": self.address, "password": PASS}, secure=True)
        self.assertContains(response, "Создать ключ")
        for label in ("Создать ключ", "Подтвердить вход"):
            self.assertContains(response, label)
            self.assertFalse(StaffSession.objects.exists())
            payload = self.answer(response.context["options"])
            response = self.client.post("/staff/passkey/", {"credential": payload}, secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.client.cookies[staff.SESSION]["secure"])
        self.assertContains(self.client.get("/staff/", secure=True), "content.view")
        self.assertEqual(StaffSession.objects.get().method, "webauthn")
        token, options = self.start()
        self.assertIsNone(passkeys.finish(token, self.answer(options)))
        token, options = self.start()
        self.assertTrue(passkeys.finish(token, self.answer(options, count=2)))
        self.assertEqual(StaffPasskey.objects.get().counter, 2)

    def test_registration_origin_rp_and_uv(self):
        for kwargs in ({"origin": "https://other.invalid"}, {"flags": 1}, {"rp": "other.invalid"}):
            token, options = self.start()
            self.assertIsNone(passkeys.finish(token, self.answer(options, **kwargs)))
            self.assertIsNone(passkeys.finish(token, self.answer(options)))
        self.assertFalse(StaffPasskey.objects.exists())

    def test_invalid_assertions(self):
        token, options = self.register()
        self.assertIsNone(passkeys.finish(token, self.answer(options, flags=1)))
        for kwargs in ({"origin": "https://other.invalid"}, {"rp": "other.invalid"}):
            token, options = self.start()
            self.assertIsNone(passkeys.finish(token, self.answer(options, **kwargs)))
        token, options = self.start()
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.assertIsNone(passkeys.finish(token, self.answer(options)))
        token, options = self.start()
        self.assertIsNone(passkeys.finish(token, "{}"))
        self.assertFalse(StaffSession.objects.exists())

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_confirmation(self):
        token, options = self.register()
        payload = self.answer(options)
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return passkeys.finish(token, payload)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(StaffSession.objects.count(), 1)

    def delegation(self, preappointed=True):
        from datetime import timedelta
        from apps.events.services import create_one_off

        token, options = self.register()
        session = passkeys.finish(token, self.answer(options))
        self.client.cookies[staff.SESSION] = str(session)
        now = timezone.now()
        self.manage = PermissionGrant.objects.create(staff=self.staff, capability="access.manage",
                                                      scope_type="global", valid_from=now)
        event = create_one_off(slug="sandbox", title="Тест", starts_at=now + timedelta(days=1),
                               ends_at=now + timedelta(days=2))
        source = PermissionGrant.objects.create(staff=self.staff, capability="event.view",
            scope_type="event", event=event.event, valid_from=now, valid_until=now + timedelta(hours=4),
            delegable=True)
        other = Account.objects.create(is_active=True)
        EmailIdentity.objects.create(account=other, email="other@example.invalid", verified_at=now)
        self.recipient = other
        if preappointed:
            self.target = StaffAccess.objects.create(account=other)
        self.data = dict(target_id=str(other.public_id), source_id=source.pk, revoke="0",
                         hours=2, reason="shift", confirmed="on")
        return session, source

    def review(self):
        result = self.client.post("/staff/access/", self.data, secure=True)
        self.assertContains(result, "Подтвердить изменение")
        return result.context["options"]

    def test_scoped_grant_and_revoke(self):
        from .models import GrantAudit
        session, source = self.delegation()
        options = self.review()
        payload = self.answer(options, count=2)
        response = self.client.post("/staff/access/confirm/", {"credential": payload}, secure=True)
        self.assertContains(response, "Изменение сохранено")
        self.assertIsNotNone(StaffSession.objects.get(pk=session).revoked_at)
        grant = self.target.grants.get()
        self.assertEqual(grant.event_id, source.event_id)
        self.assertFalse(grant.delegable)
        self.assertLess(grant.valid_until, source.valid_until)
        self.assertEqual(self.client.post("/staff/access/confirm/", {"credential": payload},
                                          secure=True).status_code, 403)
        self.data["revoke"] = "1"
        options = self.review()
        response = self.client.post("/staff/access/confirm/", {"credential": self.answer(options, count=3)},
                                    secure=True)
        self.assertContains(response, "Изменение сохранено")
        grant.refresh_from_db()
        self.assertIsNotNone(grant.revoked_at)
        self.assertEqual(GrantAudit.objects.count(), 2)

    def test_assign_checkin_by_email_to_a_regular_account(self):
        from datetime import timedelta
        from apps.events.models import EventOccurrence

        _, template = self.delegation(preappointed=False)
        meeting = EventOccurrence.objects.get(event_id=template.event_id)
        source = PermissionGrant.objects.create(
            staff=self.staff, capability="checkin.scan", scope_type="occurrence", occurrence=meeting,
            valid_from=timezone.now(), valid_until=timezone.now() + timedelta(minutes=45), delegable=True,
        )
        self.data.pop("target_id")
        self.data.update(email="other@example.invalid", source_id=source.pk)
        review = self.client.post("/staff/access/", self.data, secure=True)
        self.assertContains(review, "Проверка QR-билетов")
        self.assertContains(review, "other@example.invalid")
        appointment = StaffAccess.objects.get(account=self.recipient)
        self.assertEqual(appointment.status, "pending")
        self.assertFalse(appointment.grants.exists())
        response = self.client.post("/staff/access/confirm/",
            {"credential": self.answer(review.context["options"], count=2)}, secure=True)
        self.assertContains(response, "Изменение сохранено")
        grant = appointment.grants.get()
        self.assertEqual((grant.capability, grant.occurrence_id), ("checkin.scan", meeting.pk))
        self.assertEqual(grant.valid_until, source.valid_until)
        self.assertFalse(grant.delegable)

    def test_delegation_fences(self):
        from . import grants
        session, source = self.delegation()
        self.assertIsNone(grants.prepare(session, self.owner.public_id, source.pk, 1, "shift"))
        self.assertIsNone(grants.prepare(session, self.target.account.public_id, source.pk, 5, "shift"))
        self.assertIsNone(grants.prepare(session, self.target.account.public_id, self.manage.pk, 1, "shift"))
        options = self.review()
        self.manage.revoked_at = timezone.now()
        self.manage.save()
        self.assertIsNone(grants.apply(session, self.answer(options, count=2)))
        self.assertFalse(self.target.grants.exists())

    def test_replaced_operation_rejects_old_signature(self):
        from . import grants
        session, _ = self.delegation()
        first = self.review()
        self.data["hours"] = 1
        self.review()
        self.assertIsNone(grants.apply(session, self.answer(first, count=2)))
        self.assertFalse(self.target.grants.exists())

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_grant(self):
        from . import grants
        from .models import GrantAudit
        session, _ = self.delegation()
        payload = self.answer(self.review(), count=2)
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return grants.apply(session, payload)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(GrantAudit.objects.count(), 1)
        self.assertEqual(self.target.grants.count(), 1)

    def test_journal_scope_pagination_and_revocation(self):
        from .models import SecurityEvent
        session, _ = self.delegation()
        url = "/staff/audit/"
        self.assertEqual(self.client.get(url, secure=True).status_code, 404)
        grant = PermissionGrant.objects.create(staff=self.staff, scope_type="global",
            capability="audit.view", valid_from=timezone.now())
        SecurityEvent.objects.bulk_create([SecurityEvent(subject=self.owner.public_id,
            action="staff.mfa.denied") for _ in range(28)])
        SecurityEvent.objects.create(subject=self.owner.public_id, action="unlisted")
        filters = {"journal": "security", "days": 7, "outcome": "failed", "actor": str(self.owner.public_id)}
        with self.assertNumQueries(5):
            first = self.client.post(url, filters, secure=True)
        self.assertEqual(len(first.context["rows"]), 25)
        self.assertNotContains(first, self.address)
        self.assertNotContains(first, str(session))
        self.assertNotContains(first, "unlisted")
        self.assertIn("no-store", first["Cache-Control"])
        filters["cursor"] = first.context["cursor"]
        second = self.client.post(url, filters, secure=True)
        self.assertEqual(len(second.context["rows"]), 3)
        self.assertFalse(second.context["cursor"])
        self.assertEqual(self.client.post(url, dict(filters, days=30), secure=True).status_code, 404)
        self.assertTrue(SecurityEvent.objects.filter(action="audit.read").exists())
        grant.revoked_at = timezone.now()
        grant.save()
        self.assertEqual(self.client.post(url, filters, secure=True).status_code, 404)

    def test_grant_journal(self):
        self.delegation()
        self.client.post("/staff/access/confirm/", {"credential": self.answer(self.review(), count=2)},
                         secure=True)
        PermissionGrant.objects.create(staff=self.staff, scope_type="global", capability="audit.view",
                                       valid_from=timezone.now())
        result = self.client.get("/staff/audit/", secure=True)
        self.assertContains(result, "event.view")
        self.assertContains(result, str(self.target.account.public_id))
        self.assertNotContains(result, self.address)
        result = self.client.post("/staff/audit/", {"journal": "access", "days": 1, "scope": "global"},
                                  secure=True)
        self.assertNotContains(result, "event.view")

    def test_close_all_signed(self):
        session, _ = self.delegation()
        result = self.client.post("/staff/sessions/review/", {"device": "all"}, secure=True)
        self.assertContains(result, "Подтвердить ключом")
        data = {"operation": result.context["operation"], "credential": self.answer(result.context["options"], count=2)}
        self.assertEqual(self.client.post("/staff/sessions/confirm/", data, secure=True).status_code, 302)
        self.assertIsNotNone(StaffSession.objects.get(pk=session).revoked_at)
        self.assertEqual(self.client.get("/staff/", secure=True).status_code, 302)

    @skipUnlessDBFeature("has_select_for_update")
    def test_close_all_race(self):
        from .devices import close
        from .models import SecurityEvent
        from django.http import Http404
        session, _ = self.delegation()
        result = self.client.post("/staff/sessions/review/", {"device": "all"}, secure=True)
        payload = self.answer(result.context["options"], count=2)
        operation = result.context["operation"]
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return close(session, operation, payload)
            except Http404:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(SecurityEvent.objects.filter(action="staff.session.all").count(), 1)

    def add_key_flow(self):
        session, _ = self.delegation()
        initial = self.key, self.cid
        first = StaffPasskey.objects.get()
        self.assertEqual(self.client.post("/staff/keys/start/", {"key": first.pk}, secure=True).status_code, 403)
        result = self.client.post("/staff/keys/start/", {"key": "add"}, secure=True)
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cid = secrets.token_bytes(32)
        new = self.key, self.cid
        for expected in ("prove", "approve"):
            result = self.client.post("/staff/keys/confirm/", {"credential": self.answer(result.context["options"])},
                                      secure=True)
            self.assertEqual(result.context["phase"], expected)
            self.assertEqual(StaffPasskey.objects.count(), 1)
        self.key, self.cid = initial
        return session, first, new, result.context["options"]

    def test_backup_key_and_lost_key(self):
        session, first, new, options = self.add_key_flow()
        result = self.client.post("/staff/keys/confirm/", {"credential": self.answer(options, count=2)}, secure=True)
        self.assertContains(result, "Ключи обновлены")
        self.assertEqual(StaffPasskey.objects.count(), 2)
        self.assertIsNotNone(StaffSession.objects.get(pk=session).revoked_at)
        self.key, self.cid = new
        token, options = self.start()
        self.client.cookies[staff.SESSION] = str(passkeys.finish(token, self.answer(options, count=2)))
        result = self.client.post("/staff/keys/start/", {"key": first.pk}, secure=True)
        options = result.context["options"]
        self.assertEqual(len(options["allowCredentials"]), 1)
        result = self.client.post("/staff/keys/confirm/", {"credential": self.answer(options, count=3)}, secure=True)
        self.assertContains(result, "Ключи обновлены")
        first.refresh_from_db()
        self.assertIsNotNone(first.revoked_at)
        self.assertFalse(StaffSession.objects.filter(revoked_at=None).exists())

    def test_new_key_cannot_authorize_itself(self):
        session, first, new, options = self.add_key_flow()
        self.key, self.cid = new
        result = self.client.post("/staff/keys/confirm/", {"credential": self.answer(options, count=2)}, secure=True)
        self.assertEqual(result.status_code, 403)
        self.assertEqual(StaffPasskey.objects.count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_parallel_key_approval(self):
        from .keyring import advance
        from django.http import Http404
        session, first, new, options = self.add_key_flow()
        payload = self.answer(options, count=2)
        barrier = Barrier(2)

        def run(_):
            try:
                barrier.wait(timeout=5)
                return advance(session, payload)
            except Http404:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run, range(2))), 1)
        self.assertEqual(StaffPasskey.objects.count(), 2)
