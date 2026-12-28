"""Optional local-only test: python manage.py test scripts.staff_browser."""
import datetime
import os
import secrets
import ssl
import threading
from contextlib import contextmanager
from wsgiref.simple_server import make_server, WSGIRequestHandler

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.accounts.models import Account, EmailIdentity, PermissionGrant, StaffAccess, StaffSession
from apps.accounts.tests import SANDBOX


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


@contextmanager
def local_https():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = timezone.now()
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with os.fdopen(os.memfd_create("sandbox"), "wb") as pem:
        pem.write(cert.public_bytes(serialization.Encoding.PEM))
        pem.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
        pem.flush()
        tls.load_cert_chain(f"/proc/self/fd/{pem.fileno()}")
    handler = StaticFilesHandler(get_wsgi_application())
    def app(environ, start):
        environ["HTTPS"] = "on"
        environ["wsgi.url_scheme"] = "https"
        return handler(environ, start)
    with make_server("127.0.0.1", 0, app, handler_class=Quiet) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        origin = f"https://localhost:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with override_settings(STAFF_ORIGIN=origin):
                yield origin
        finally:
            server.shutdown()
            thread.join()


@override_settings(**SANDBOX, ENABLE_REGISTRATION_SANDBOX=True)
class BrowserTests(TransactionTestCase):
    def test_staff(self):
        password = secrets.token_urlsafe(32)
        owner = Account.objects.create(is_active=True)
        owner.set_password(password)
        owner.save()
        email = "browser@example.invalid"
        EmailIdentity.objects.create(account=owner, email=email, verified_at=timezone.now())
        staff = StaffAccess.objects.create(account=owner, factor_type="webauthn")
        for cap in ("registration.manage","live.configure","live.override","media.manage", "media.publish", "audit.view", "access.manage", "content.edit", "content.publish", "event.manage", "event.publish", "event.cancel"):
            PermissionGrant.objects.create(staff=staff, scope_type="global", capability=cap,
                                            valid_from=timezone.now(), delegable=cap == "content.edit")
        from apps.events.models import EventCategory
        from apps.events.services import create_one_off
        starts = timezone.now() + datetime.timedelta(days=1)
        category = EventCategory.objects.create(code="test", label="Тестовая категория")
        create_one_off(slug="browser-test", title="Тестовая встреча", starts_at=starts,
                       ends_at=starts + datetime.timedelta(days=1), category=category,
                       online_description="Проверка формата", status="published")
        with local_https() as origin, sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH", "/usr/bin/chromium"))
            page = browser.new_page(ignore_https_errors=True, viewport={"width": 390, "height": 844})
            page.set_default_timeout(5000)
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                       else route.abort())
            cdp = page.context.new_cdp_session(page)
            cdp.send("WebAuthn.enable")
            spec = {"options": {
                "protocol": "ctap2", "transport": "usb", "hasUserVerification": True,
                "isUserVerified": True, "automaticPresenceSimulation": True}}
            original = cdp.send("WebAuthn.addVirtualAuthenticator", spec)["authenticatorId"]

            def presence(device, enabled):
                cdp.send("WebAuthn.setAutomaticPresenceSimulation",
                         {"authenticatorId": device, "enabled": enabled})

            page.goto(origin + "/staff/login/")
            page.fill("[name=email]", email)
            page.fill("[name=password]", password)
            page.locator("main button").click()
            page.get_by_text("Создать ключ", exact=True).click()
            page.get_by_text("Подтвердить вход", exact=True).click()
            page.wait_for_url(origin + "/staff/")
            page.goto(origin + "/staff/keys/")
            page.get_by_text("Добавить запасной ключ", exact=True).click()
            presence(original, False)
            backup = cdp.send("WebAuthn.addVirtualAuthenticator", spec)["authenticatorId"]
            page.get_by_text("Создать ключ", exact=True).click()
            page.get_by_text("Проверьте запасной ключ", exact=True).wait_for()
            page.get_by_text("Подтвердить ключом", exact=True).click()
            page.get_by_text("Подтвердите добавление ключа", exact=True).wait_for()
            presence(backup, False)
            presence(original, True)
            page.get_by_text("Подтвердить ключом", exact=True).click()
            page.get_by_text("Ключи обновлены", exact=True).wait_for()
            cdp.send("WebAuthn.removeVirtualAuthenticator", {"authenticatorId": original})
            presence(backup, True)

            def login_with_backup():
                page.goto(origin + "/staff/login/")
                page.fill("[name=email]", email)
                page.fill("[name=password]", password)
                page.locator("main button").click()
                page.get_by_text("Подтвердить вход", exact=True).click()
                page.wait_for_url(origin + "/staff/")

            login_with_backup()
            page.goto(origin + "/staff/keys/")
            page.get_by_text("Отозвать ключ №").first.click()
            page.get_by_text("Подтвердить ключом", exact=True).click()
            page.get_by_text("Ключи обновлены", exact=True).wait_for()
            login_with_backup()
            page.goto(origin + "/staff/pages/about/")
            page.fill("[name=body]", "Пример вводного текста")
            page.select_option("[name=blocks-0-kind]", "faq")
            page.fill("[name=blocks-0-heading]", "Как нас найти?")
            page.fill("[name=blocks-0-text]", "Пример ответа")
            page.get_by_text("Сохранить черновик", exact=True).click()
            page.get_by_text("Предпросмотр черновика №1").click()
            page.get_by_text("Как нас найти?").click()
            page.get_by_text("Пример ответа").wait_for()
            page.get_by_text("К редактору").click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Опубликовать сейчас", exact=True).click()
            page.get_by_text("На сайте версия №1").click()
            page.get_by_text("Пример вводного текста").wait_for()
            page.goto(origin + "/staff/notices/new/")
            page.fill("[name=title]", "Пример баннера")
            page.fill("[name=summary]", "Подробности встречи")
            end = timezone.localtime() + datetime.timedelta(hours=3)
            page.fill("[name=show_until]", end.strftime("%Y-%m-%dT%H:%M"))
            page.check("[name=featured]")
            page.get_by_text("Сохранить черновик", exact=True).click()
            page.get_by_text("Предпросмотр черновика №1").click()
            page.locator("main h1", has_text="Пример баннера").wait_for()
            page.get_by_text("К объявлению", exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Утвердить показ", exact=True).click()
            page.get_by_text("Открыть на сайте", exact=True).click()
            page.get_by_text("Подробности встречи", exact=True).wait_for()
            page.goto(origin + "/events/")
            page.select_option("[name=category]", "test")
            page.select_option("[name=span]", "7")
            page.get_by_text("Показать", exact=True).click()
            page.get_by_text("Тестовая встреча", exact=True).click()
            page.get_by_text("Онлайн · Проверка формата").wait_for()
            page.goto(origin + "/staff/events/new/")
            page.fill("[name=title]", "Пример конференции")
            page.fill("[name=description]", "Тестовое описание конференции")
            page.fill("[name=online_description]", "Тестовый онлайн-формат")
            first = timezone.localtime() + datetime.timedelta(days=2)
            page.fill("[name=starts_at]", first.strftime("%Y-%m-%dT%H:%M"))
            page.fill("[name=ends_at]", (first + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
            page.get_by_text("Сохранить черновик", exact=True).click()
            page.get_by_text("Предпросмотр версии №1").click()
            page.get_by_text("Тестовое описание конференции").wait_for()
            page.get_by_text("К редактору мероприятия").click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Утвердить публикацию").click()
            page.get_by_text("Открыть на сайте", exact=True).click()
            page.get_by_text("Тестовое описание конференции").wait_for()
            page.goto(origin + "/staff/events/")
            page.get_by_text("Пример конференции", exact=True).click()
            page.get_by_text("Изменить эту встречу").click()
            page.select_option("[name=action]", "cancel")
            page.get_by_text("Проверить последствия").click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Подтвердить изменение встречи").click()
            page.get_by_text("Открыть на сайте", exact=True).click()
            page.get_by_text("Мероприятие отменено.").wait_for()
            page.goto(origin + "/staff/events/new/")
            page.fill("[name=title]", "Тест серии")
            page.fill("[name=description]", "Описание серии")
            page.fill("[name=online_description]", "Тестовый онлайн-формат")
            page.fill("[name=starts_at]", first.strftime("%Y-%m-%dT%H:%M"))
            page.fill("[name=ends_at]", (first + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
            page.fill("[name=interval_weeks]", "1")
            page.get_by_text("Сохранить черновик", exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Утвердить публикацию").click()
            page.get_by_text("Изменить эту и следующие").nth(1).click()
            series_path = page.url.removeprefix(origin)
            page.fill("[name=form-0-minutes]", "45")
            page.get_by_text("Проверить изменения", exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Опубликовать расписание").click()
            page.get_by_text("Изменить расписание серии").wait_for()
            page.goto(origin + "/staff/directory/")
            page.get_by_text("Добавить контакт").click()
            contact_path = page.url.removeprefix(origin)
            page.select_option("[name=kind]", "email")
            page.fill("[name=label]", "Общие вопросы")
            page.fill("[name=value]", "office@example.invalid")
            page.get_by_text("Сохранить черновик", exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Опубликовать черновик").click()
            page.get_by_text("На сайте", exact=True).wait_for()
            page.goto(origin + "/visit/")
            page.locator("main a[href='mailto:office@example.invalid']").wait_for()
            page.goto(origin + "/staff/directory/")
            page.get_by_text("Добавить церковь в другом городе").click()
            page.fill("[name=city]", "Тестоград")
            page.fill("[name=name]", "Пример")
            page.fill("[name=email]", "other@example.invalid")
            page.get_by_text("Сохранить черновик", exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Опубликовать черновик").click()
            page.get_by_text("На сайте", exact=True).wait_for()
            page.goto(origin + "/map/")
            page.get_by_text("Церкви в других городах", exact=True).click()
            page.locator("main a[href='mailto:other@example.invalid']").wait_for()
            page.goto(origin + "/staff/groups/")
            page.get_by_text("Добавить район или формат").click()
            page.fill("[name=name]", "Тестовый район")
            page.get_by_text("Добавить значение").click()
            page.get_by_text("Добавить группу", exact=True).click()
            group_path = page.url.removeprefix(origin)
            page.fill("[name=title]", "Утренняя группа")
            page.select_option("[name=district]", label="Тестовый район")
            page.select_option("[name=fallback]", index=1)
            page.select_option("[name=availability]", "open")
            page.get_by_text("Сохранить черновик", exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Опубликовать черновик").click()
            page.get_by_text("Проверить видимость").click()
            page.get_by_text("Утренняя группа", exact=True).wait_for()
            group_public = page.url.removeprefix(origin)
            page.goto(origin + "/staff/ministries/")
            page.get_by_text("Добавить служение", exact=True).click()
            ministry_path = page.url.removeprefix(origin)
            page.fill("[name=title]", "Команда встречи")
            page.fill("[name=summary]", "Встречаем гостей")
            page.select_option("[name=contact]", index=1)
            page.select_option("[name=participation]", "team")
            page.get_by_text("Сохранить черновик", exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Опубликовать черновик").click()
            page.get_by_text("Проверить видимость").click()
            page.get_by_text("Хочу помочь", exact=True).wait_for()
            ministry_public = page.url.removeprefix(origin)
            page.goto(origin + "/search/")
            page.fill("[name=q]", "Команда встречи")
            page.get_by_text("Найти", exact=True).click()
            self.assertIn("Команда встречи", page.locator("body").inner_text())
            page.get_by_text("Команда встречи", exact=True).click()
            page.wait_for_url(origin + ministry_public)
            page.goto(origin + "/staff/verses/")
            page.get_by_text("Добавить проверяемый текст").click()
            for field,value in dict(text="Вымышленная тестовая строка",reference="Образец 1",passage="test",
                                    translation="Тестовый перевод",attribution="Учебный пример",
                                    source="Синтетическая запись").items():
                page.fill(f"[name={field}]",value)
            page.get_by_text("Сохранить для проверки").click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Разрешить публикацию").click()
            page.locator("select[name=pk]").first.select_option(index=1)
            page.locator("[name=confirm]").first.check()
            page.get_by_text("Назначить",exact=True).first.click()
            page.get_by_text("Открыть на сайте", exact=True).click()
            page.get_by_text("Вымышленная тестовая строка").wait_for()
            page.get_by_text("Ссылка на этот день").click()
            verse_path = page.url.removeprefix(origin)
            page.goto(origin + "/staff/library/")
            page.get_by_text("Добавить материал",exact=True).click()
            material_path = page.url.removeprefix(origin)
            page.fill("[name=title]","Тестовая запись")
            page.select_option("[name=kind]", "sermon")
            page.get_by_text("Сохранить черновик",exact=True).click()
            page.fill("[name=url]","https://youtu.be/test0000000")
            page.fill("[name=expires_at]",first.strftime("%Y-%m-%dT%H:%M"))
            page.get_by_text("Добавить источник",exact=True).click()
            page.locator("[name=confirm]").first.check()
            page.get_by_text("Разрешить источник",exact=True).click()
            page.get_by_text("Отозвать источник",exact=True).wait_for()
            page.locator("[name=confirm]").last.check()
            page.get_by_text("Опубликовать черновик",exact=True).click()
            page.get_by_text("Проверить видимость").click()
            page.get_by_text("Смотреть на YouTube",exact=True).wait_for()
            material_public = page.url.removeprefix(origin)
            page.goto(origin + "/staff/library/channels/")
            page.select_option("[name=provider]", "youtube")
            page.fill("[name=identifier]", "demo")
            page.fill("[name=owner]", "Пример")
            page.select_option("[name=kind]", "service")
            page.fill("[name=expires_at]",first.strftime("%Y-%m-%dT%H:%M"))
            page.get_by_text("Создать канал",exact=True).click()
            page.fill("[name=payload]", '[{"id":"test0000001","channel":"demo","title":"Образец","date":"2020-01-01","public":true,"rights":true}]')
            channel_path = page.url.removeprefix(origin)
            page.get_by_text("Проверить без публикации",exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Применить проверенный пакет").click()
            page.get_by_text("Добавлено 1",exact=False).wait_for()
            page.goto(origin + "/staff/live/")
            page.select_option("[name=occurrence]",index=1)
            page.fill("[name=url]","https://youtu.be/live0000000")
            page.get_by_text("Проверить привязку",exact=True).click()
            page.get_by_text("Подтвердить ключом",exact=True).click()
            page.get_by_text("Проверить текущий эфир",exact=True).click()
            page.get_by_text("Подтвердить ключом",exact=True).click()
            page.get_by_text("Ручное подтверждение до",exact=False).wait_for()
            page.goto(origin + "/")
            page.get_by_text("В эфире",exact=True).wait_for()
            page.goto(origin + "/staff/live/")
            page.get_by_text("Скрыть сеанс",exact=True).click()
            page.get_by_text("Подтвердить ключом",exact=True).click()
            page.get_by_text("Сеанс скрыт",exact=True).wait_for()
            from django.core import mail
            page.goto(origin + "/staff/events/new/")
            page.fill("[name=title]","Запись гостей")
            page.fill("[name=description]","Вымышленное мероприятие")
            page.fill("[name=online_description]","Тест")
            page.fill("[name=starts_at]", first.strftime("%Y-%m-%dT%H:%M"))
            page.fill("[name=ends_at]", (first + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
            page.select_option("[name=registration_mode]","free")
            page.get_by_text("Сохранить черновик",exact=True).click()
            page.locator("[name=confirm]").check()
            page.get_by_text("Утвердить публикацию").click()
            page.get_by_text("Настроить регистрацию").click()
            page.locator("[name=enabled]").check()
            page.fill("[name=capacity]","5")
            page.locator("[name=ticketed]").check()
            page.fill("[name=checkin_start]",(first-datetime.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"))
            page.fill("[name=checkin_end]",(first+datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
            page.locator("[name=confirm]").check()
            page.get_by_text("Сохранить условия").click()
            page.get_by_text("К мероприятию",exact=True).click()
            page.get_by_text("Записаться бесплатно").click()
            start_path = page.url.removeprefix(origin)
            page.fill("[name=email]","guest@example.invalid")
            page.fill("[name=quantity]","2")
            page.get_by_text("Получить тестовый код").click()
            page.locator("[name=code]").wait_for()
            page.fill("[name=code]",mail.outbox[-1].body.split()[-1])
            page.get_by_text("Подтвердить почту").click()
            for index in range(2):
                page.fill(f"[name=person-{index}-first_name]","Тест")
                page.fill(f"[name=person-{index}-last_name]","Пример")
            page.locator("[name=consent]").check()
            page.get_by_text("Подтвердить бесплатную запись").click()
            page.get_by_text("Отменить запись участника 1",exact=True).click()
            page.locator("[name=confirm]").first.check()
            page.get_by_text("Отменить эту запись").first.click()
            page.get_by_text("Запись отменена",exact=True).wait_for()
            receipt_path = page.url.removeprefix(origin)
            page.get_by_text("Билет участника 2",exact=True).click()
            page.get_by_text("Скачать билет в PDF").wait_for()
            ticket_path = page.url.removeprefix(origin)
            self.assertTrue(page.locator("img.ticket-qr").evaluate("img => img.complete && img.naturalWidth > 200"))
            from concurrent.futures import ThreadPoolExecutor
            def scan_fixture():
                from apps.registration.models import Ticket
                from django.db import close_old_connections
                from django.conf import settings
                from cryptography.fernet import Fernet
                try:
                    ticket = Ticket.objects.get(participant__position=2)
                    PermissionGrant.objects.create(staff=staff,capability="checkin.scan",
                        scope_type="occurrence",occurrence=ticket.participant.booking.admission.occurrence,
                        valid_from=timezone.now(),valid_until=timezone.now()+datetime.timedelta(hours=1))
                    return Fernet(settings.TICKET_KEY).decrypt(bytes(ticket.encrypted_token)).decode()
                finally:
                    close_old_connections()
            with ThreadPoolExecutor(1) as pool:
                synthetic_code = pool.submit(scan_fixture).result()
            page.goto(origin+"/staff/desk/")
            page.locator("main a").first.click()
            page.fill("[name=code]",synthetic_code)
            page.get_by_text("Проверить и отметить вход",exact=True).click()
            page.get_by_text("Вход отмечен",exact=True).wait_for()
            desk_path = page.url.removeprefix(origin)
            guest = browser.new_page(ignore_https_errors=True, viewport={"width":320,"height":640})
            guest.set_default_timeout(5000)
            guest.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            self.assertEqual(guest.goto(origin + receipt_path).status,404)
            guest.goto(origin + "/tickets/find/")
            guest.fill("[name=email]","guest@example.invalid")
            guest.get_by_text("Получить код для поиска").click()
            guest.locator("[name=code]").wait_for()
            guest.fill("[name=code]",mail.outbox[-1].body.split()[-1])
            guest.get_by_text("Проверить код",exact=True).click()
            guest.get_by_text("Открыть запись №",exact=False).click()
            guest.get_by_text("Билет участника 2",exact=True).click()
            guest.get_by_text("Вход отмечен",exact=False).wait_for()
            guest.close()
            for width, height in [(320,640),(390,844),(768,1024),(1024,768),(1440,900),(1920,1080)]:
                page.set_viewport_size({"width":width, "height":height})
                for path in ("/", "/events/", "/events/browser-test/", "/about/", "/visit/", "/alpha/", "/accounts/recover/",
                             "/staff/", "/staff/audit/", "/staff/access/", "/staff/keys/", "/staff/recover/", "/staff/pages/", "/staff/pages/about/", "/staff/notices/", "/staff/notices/new/", "/staff/events/", "/staff/events/new/", series_path, "/staff/directory/", contact_path, "/map/", "/regional-churches/", "/groups/", group_public, group_path, "/staff/groups/", "/ministries/", ministry_public, ministry_path, "/staff/ministries/", "/search/", "/verse/", verse_path, "/staff/verses/", "/library/", "/staff/library/", material_path, material_public, "/staff/library/channels/", channel_path, "/live/", "/staff/live/", start_path, receipt_path, ticket_path, "/staff/desk/", desk_path, "/tickets/find/", "/staff/sessions/"):
                    response = page.goto(origin + path)
                    self.assertEqual(response.status, 200, (width, path))
                    self.assertEqual(page.url, origin + path)
                    self.assertEqual(page.locator("main h1").count(), 1)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"),
                                    (width, path))
            page.get_by_text("Завершить все сеансы", exact=True).click()
            page.get_by_text("Подтвердить ключом", exact=True).click()
            page.wait_for_url(origin + "/staff/login/")
            browser.close()
        self.assertEqual(StaffSession.objects.filter(revoked_at__isnull=False).count(), 3)
