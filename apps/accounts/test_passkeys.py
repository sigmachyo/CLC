"""Ephemeral ES256 authenticator for the local RP. No keys written to disk."""
import hashlib
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings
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

    @skipUnless(connection.vendor == "postgresql", "row locks")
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
