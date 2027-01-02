"""Loopback-only interactive KCLC fixture. All data and credentials in this folder are synthetic."""

import argparse
import html
import json
import os
from pathlib import Path
import secrets
from socketserver import ThreadingMixIn
import ssl
import sys
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from wsgiref.simple_server import WSGIServer, WSGIRequestHandler, make_server

from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
import pyotp


REPO = Path(__file__).resolve().parent
ROOT = REPO / "private" / "local-interactive"
HOST = "localhost:8443"
ORIGIN = "https://" + HOST
ROLES = {
    "member": ("Участник", "Личный кабинет, история и готовый QR-билет.", ()),
    "editor": ("Редактор", "Страницы, черновики, объявления и медиатека.",
               ("content.view", "content.edit", "media.library", "media.manage")),
    "manager": ("Координатор", "CMS, публикация, события, регистрация и тестовые платежи.",
                ("content.view", "content.edit", "content.publish", "event.view", "event.manage",
                 "event.publish", "event.cancel", "registration.view", "registration.manage",
                 "media.library", "media.manage", "media.publish", "contact.edit", "contact.manage",
                 "places.edit", "places.manage", "groups.edit", "groups.manage", "ministry.edit",
                 "ministry.manage", "verse.edit", "verse.manage", "system.status", "pricing.manage",
                 "finance.view", "finance.reconcile")),
    "desk": ("Сотрудник стойки", "Поиск и проверка QR на одной тестовой встрече.", ()),
}


def fixture_keys():
    path = ROOT / "credentials.json"
    if not path.exists():
        keys = {
            "secret": secrets.token_urlsafe(48),
            "verification": secrets.token_urlsafe(48),
            "factor": Fernet.generate_key().decode("ascii"),
            "ticket": Fernet.generate_key().decode("ascii"),
            "access": secrets.token_urlsafe(24),
            "roles": {
                role: {"email": f"kclc.{role}@example.invalid", "password": secrets.token_urlsafe(18),
                       "totp": pyotp.random_base32() if role != "member" else ""}
                for role in ROLES
            },
        }
        with path.open("x", encoding="utf-8") as file:
            json.dump(keys, file, indent=2)
    keys = json.loads(path.read_text(encoding="utf-8"))
    if "helper" not in keys["roles"]:
        keys["roles"]["helper"] = {"email": "kclc.helper@example.invalid",
                                   "password": secrets.token_urlsafe(18), "totp": ""}
        next_path = path.with_suffix(".tmp")
        next_path.write_text(json.dumps(keys, indent=2), encoding="utf-8")
        next_path.replace(path)
    return keys


def certificate():
    cert_path = ROOT / "localhost.crt"
    key_path = ROOT / "localhost.key"
    if not cert_path.exists() and not key_path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
        now = datetime.now(timezone.utc)
        cert = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=120))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256())
        )
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def configure_settings(keys, mysql):
    sys.path.insert(0, str(REPO))
    os.chdir(REPO)
    os.environ["DJANGO_SETTINGS_MODULE"] = "kclc.settings.development"
    for key in ("DB_ENGINE", "DB_NAME"):
        os.environ.pop(key, None)

    import django
    from django.conf import settings
    state = ROOT / "runtime"
    state.mkdir(exist_ok=True)
    settings.DATABASES["default"]["NAME"] = state / "staff-demo.sqlite3"
    if mysql:
        connection = json.loads((ROOT / "mysql" / "connection.json").read_text(encoding="utf-8"))
        if (connection["host"], connection["port"], connection["name"]) != ("127.0.0.1", "55308", "kclc_interactive"):
            raise RuntimeError("The interactive fixture requires its dedicated local database")
        settings.DATABASES["default"] = {
            "ENGINE": "django.db.backends.mysql", "NAME": connection["name"], "USER": connection["user"],
            "PASSWORD": connection["password"], "HOST": connection["host"], "PORT": connection["port"],
            "OPTIONS": {"charset": "utf8mb4", "connect_timeout": 5},
        }
    settings.ALLOWED_HOSTS = ["localhost"]
    settings.SECRET_KEY = keys["secret"]
    settings.VERIFICATION_HMAC_KEY = keys["verification"]
    settings.STAFF_FACTOR_KEY = keys["factor"].encode("ascii")
    settings.TICKET_KEY = keys["ticket"].encode("ascii")
    settings.STAFF_ORIGIN = ORIGIN
    settings.EDITORIAL_STORAGE = state / "covers"
    settings.LOCAL_PRESENTATION = True
    settings.ENABLE_LOCAL_AUTH_SANDBOX = True
    settings.ENABLE_REGISTRATION_SANDBOX = True
    settings.ENABLE_FINANCE_SANDBOX = True
    settings.SANDBOX_SIGNAL_TOKEN = ""
    settings.SESSION_COOKIE_NAME = "kclc_staff_demo_session"
    settings.CSRF_COOKIE_NAME = "kclc_staff_demo_csrf"
    settings.SESSION_COOKIE_SECURE = True
    settings.CSRF_COOKIE_SECURE = True
    django.setup()


def setup(keys, mysql):
    configure_settings(keys, mysql)
    from django.core.management import call_command
    from django.db import transaction
    from apps.church.models import Location, Ministry
    from apps.content.showcase_import import import_showcase
    from showcase import load_public_examples

    call_command("migrate", interactive=False, verbosity=0)
    with transaction.atomic():
        if not Ministry.objects.exists() and not Location.objects.exists():
            load_public_examples()
        import_showcase()
        fixture = seed(keys)
        if not mysql:
            from apps.accounts.grants import DELEGABLE
            from apps.accounts.models import PermissionGrant, StaffAccess
            from django.utils import timezone
            manager = StaffAccess.objects.get(account__emails__email=keys["roles"]["manager"]["email"])
            if manager.factor_type == "totp":
                manager.factor_type = "webauthn"
                manager.status = "pending"
                manager.access_version += 1
                manager.save(update_fields=["factor_type", "status", "access_version"])
                manager.grants.filter(capability__in=DELEGABLE).update(delegable=True)
                PermissionGrant.objects.create(staff=manager, capability="access.manage", scope_type="global",
                                               valid_from=timezone.now())
        return fixture


def seed(keys):
    from django.utils import timezone
    from apps.accounts import mfa
    from apps.accounts.models import Account, EmailIdentity, PermissionGrant, StaffAccess, StaffFactor
    from apps.events import editorial
    from apps.events.models import Event, EventCategory, EventRevision
    from apps.registration import account_checkout, services
    from apps.registration.models import AccountBooking, Admission

    now = timezone.now()
    accounts, staff = {}, {}
    for role, record in keys["roles"].items():
        identity = EmailIdentity.objects.filter(email=record["email"]).select_related("account").first()
        if identity:
            accounts[role] = identity.account
        else:
            account = Account(is_active=True, first_name="Помощник" if role == "helper" else ROLES[role][0], last_name="Демо")
            account.set_password(record["password"])
            account.save()
            EmailIdentity.objects.create(account=account, email=record["email"], verified_at=now)
            accounts[role] = account
        if not record["totp"]:
            continue
        access, created = StaffAccess.objects.get_or_create(
            account=accounts[role], defaults={"status": "active", "factor_type": "totp"},
        )
        staff[role] = access
        if created:
            secret = Fernet(keys["factor"].encode("ascii")).encrypt(record["totp"].encode("ascii"))
            StaffFactor.objects.create(staff=access, ciphertext=secret, last_step=0, confirmed_at=now)
            mfa.audit(accounts[role], "staff.factor.enrolled")
            for capability in ROLES[role][2]:
                PermissionGrant.objects.create(staff=access, capability=capability, scope_type="global",
                                               valid_from=now)

    event, created = Event.objects.get_or_create(slug="kclc-local-ticket-demo")
    if created:
        category, _ = EventCategory.objects.get_or_create(code="local-demo", defaults={"label": "Локальное демо"})
        revision = EventRevision.objects.create(
            event=event, number=1, author=accounts["manager"].public_id, title="Демо · встреча с QR-билетом",
            description="Вымышленная бесплатная встреча для просмотра кабинета и проверки стойки.",
            registration_mode="free", online_description="Учебный пример. Реальной встречи нет.",
            category=category, starts_at=now + timedelta(days=14), ends_at=now + timedelta(days=14, hours=2),
        )
        editorial.apply_revision(event, revision, now)
        editorial.record(event, accounts["manager"].public_id, "publish", revision.number)
    meeting = event.occurrences.get()
    for role in ("manager",):
        for capability in ("checkin.scan", "checkin.lookup"):
            PermissionGrant.objects.get_or_create(
                staff=staff[role], capability=capability, scope_type="occurrence", occurrence=meeting,
                revoked_at=None, defaults={"valid_from": now, "valid_until": meeting.effective_end_at},
            )
    if created:
        coordinator = keys["roles"]["manager"]
        proof, _ = mfa.begin(coordinator["email"], coordinator["password"], "fixture")
        key = mfa.confirm(proof, pyotp.TOTP(coordinator["totp"]).now())
        if not key:
            raise RuntimeError("Demo MFA setup did not produce a valid staff session")
        admission = services.configure(
            key, meeting, 0, enabled=True, named=True, capacity=40, per_booking=4,
            opens_at=now - timedelta(minutes=1), closes_at=meeting.effective_start_at,
            ticketed=True, checkin_start=now - timedelta(minutes=1), checkin_end=meeting.effective_end_at,
        )
        from apps.accounts.models import StaffSession
        StaffSession.objects.filter(pk=key).update(revoked_at=timezone.now())
    else:
        admission = Admission.objects.get(occurrence=meeting)
    row = AccountBooking.objects.filter(account=accounts["member"], booking__admission=admission).first()
    if row:
        booking = row.booking
    else:
        browser = uuid4()
        proof = account_checkout.begin(admission, browser, accounts["member"], 1)
        booking = services.complete(proof.pk, browser, [{"first_name": "Демо", "last_name": "Участник"}],
                                    consent=services.TERMS, account=accounts["member"])
    return meeting, booking, booking.participants.get(position=1).ticket


def links(keys, fixture):
    from django.urls import reverse
    meeting, booking, ticket = fixture
    return {
        "guide": "/_local/" + keys["access"] + "/",
        "staff": reverse("staff_login"),
        "account": reverse("account_login"),
        "profile": reverse("account_profile"),
        "event": reverse("event_detail", args=[meeting.event.slug]),
        "desk": reverse("desk", args=[meeting.public_id]),
        "receipt": reverse("guest_receipt", args=[booking.pk]),
        "ticket": reverse("ticket", args=[ticket.pk]),
        "qr": reverse("ticket_qr", args=[ticket.pk, ticket.generation]),
        "pdf": reverse("ticket_pdf", args=[ticket.pk, ticket.generation]),
    }


def access_page(keys, urls):
    tiles = []
    for role, (name, detail, _) in ROLES.items():
        if role not in ("manager", "member"):
            continue
        if role == "manager":
            name, detail = "Администратор", "Мероприятия, публикации и права доступа."
        record = keys["roles"][role]
        login = urls["account"] if role == "member" else urls["staff"]
        if role == "manager" and ROOT == REPO / "private" / "local-interactive":
            detail += " Для входа используйте локальный ключ доступа."
        tile = [
            f"<section><h2>{name}</h2><p>{detail}</p>",
            f'<p>Почта <code>{html.escape(record["email"])}</code></p>',
            f'<p>Пароль <code>{html.escape(record["password"])}</code></p>',
        ]
        tile.append(f'<p><a href="{login}" target="_blank" rel="noopener">Открыть форму входа ↗</a></p></section>')
        tiles.append("".join(tile))
    return """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Тестовые аккаунты KCLC</title>
<style>
body{background:#faf8f3;color:#171a2d;font:16px/1.5 system-ui,sans-serif;margin:0}
main{max-width:920px;margin:auto;padding:clamp(16px,5vw,44px)}
h1{font-size:clamp(28px,5vw,48px);line-height:1.1;margin:.3em 0}
.roles{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,290px),1fr));gap:14px}
section{padding:18px;border:1px solid #d5d0c6;border-radius:16px;background:white;overflow-wrap:anywhere}
h2{margin:0;font-size:1.35rem}
code{background:#f2eee6;padding:.15em .3em;font-size:1rem}
.otp{font:700 1.45rem monospace;letter-spacing:.1em}
a{color:#243f71}
</style>
<main><h1>Тестовые аккаунты KCLC</h1>
<p>Скопируйте почту и пароль, затем откройте форму входа.</p>
<div class="roles">""" + "".join(tiles) + """</div>
<p>В разделе «Права доступа» администратор может назначить участнику проверку QR-билетов на выбранной встрече.</p>
<details><summary>Помощник стойки — почта и пароль</summary><p>Почта <code>""" + html.escape(keys["roles"]["helper"]["email"]) + """</code><br>
Пароль <code>""" + html.escape(keys["roles"]["helper"]["password"]) + """</code></p>
<p>После назначения откройте вход для сотрудников в отдельном окне. При настройке второго фактора следуйте подсказкам на экране.</p></details>
<p>Участнику после входа доступны <a href="/profile/bookings/" target="_blank" rel="noopener">билеты и заказы</a>.
Стойка открывается из панели Staff.</p>
</main>
</html>"""


class LoopbackServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    request_queue_size = 32

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(10)
            secured = self.tls.wrap_socket(request, server_side=True)
        except OSError:
            request.close()
            return
        super().process_request_thread(secured, client_address)


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def serve(keys, urls, cert_path, key_path):
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application

    from django.conf import settings
    settings.DEBUG = False
    django_app = StaticFilesHandler(get_wsgi_application())
    page = access_page(keys, urls).encode("utf-8")

    def app(environ, start):
        environ["HTTPS"] = "on"
        environ["wsgi.url_scheme"] = "https"
        if (environ.get("HTTP_HOST"), environ.get("REMOTE_ADDR")) != (HOST, "127.0.0.1"):
            start("400 Bad Request", [("Content-Type", "text/plain")])
            return [b"Expected localhost"]
        if environ["PATH_INFO"] != urls["guide"] or environ["REQUEST_METHOD"] != "GET":
            return django_app(environ, start)
        payload, content_type = page, "text/html; charset=utf-8"
        start("200 OK", [
            ("Content-Type", content_type), ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
            ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"),
            ("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
             "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"),
        ])
        return [payload]

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert_path, key_path)
    with make_server("127.0.0.1", int(HOST.rsplit(":", 1)[1]), app, server_class=LoopbackServer, handler_class=Quiet) as server:
        server.tls = tls
        print(f"Сайт: {ORIGIN} · Памятка: {ROOT / 'accounts-local.html'}", flush=True)
        server.serve_forever()


def main():
    global ROOT, HOST, ORIGIN
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workstation", action="store_true", help="Use this workstation's prepared MySQL sandbox")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--init-only", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a local port from 1024 through 65535")
    if args.workstation:
        ROOT = REPO / "private" / "windows-runtime" / "staff-demo"
        if not (ROOT / "mysql" / "import-complete").is_file():
            parser.error("Run the prepared workstation MySQL sandbox first")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    HOST = f"localhost:{args.port}"
    ORIGIN = f"https://{HOST}"
    cert_path, key_path = certificate()
    keys = fixture_keys()
    urls = links(keys, setup(keys, args.workstation))
    (ROOT / "links.json").write_text(json.dumps(urls), encoding="utf-8")
    (ROOT / "accounts-local.html").write_text(
        '<!doctype html><html lang="ru"><meta charset="utf-8"><title>KCLC</title>'
        f'<a href="{html.escape(ORIGIN + urls["guide"], quote=True)}">Открыть памятку с тестовыми аккаунтами</a></html>',
        encoding="utf-8",
    )
    if not args.init_only:
        serve(keys, urls, cert_path, key_path)


if __name__ == "__main__":
    main()
