"""Local conference rehearsal. Run via scripts/demo.py."""
import datetime
import os
import select
import sys
import secrets
import pyotp
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.core import mail
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.accounts.models import Account, EmailIdentity, PermissionGrant, StaffAccess
from apps.accounts.tests import SANDBOX
from apps.billing.models import Attempt
from apps.billing.settlement import check, simulate
from apps.registration.models import Ticket
from scripts.staff_browser import local_https


def database(fn):
    def task():
        try:
            return fn()
        finally:
            connections.close_all()
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(task).result()


@override_settings(**SANDBOX, ENABLE_REGISTRATION_SANDBOX=True, ENABLE_FINANCE_SANDBOX=True, CONFERENCE_DEMO=True)
class ConferenceDemo(TransactionTestCase):
    def test_conference(self):
        interactive = bool(os.getenv("DEMO_INTERACTIVE"))
        shots = os.getenv("DEMO_SHOTS")

        def show(tab, name):
            tab.bring_to_front()
            self.assertTrue(tab.evaluate("document.documentElement.scrollWidth <= innerWidth"), name)
            if shots:
                # Extend only for capture so the fixed mobile bar stays below the form.
                viewport = tab.viewport_size
                extend = viewport["width"] < 960 and tab.locator(".site-nav").count()
                try:
                    if extend:
                        tab.set_viewport_size(dict(viewport, height=tab.evaluate("document.documentElement.scrollHeight")))
                    tab.screenshot(path=Path(shots)/(name+".png"), full_page=True,
                                   mask=[tab.locator("img.ticket-qr, input[name=code]")], mask_color="#374656")
                finally:
                    if extend:
                        tab.set_viewport_size(viewport)
            if interactive:
                print(name+" · Enter для продолжения", flush=True)
                while not select.select([sys.stdin], [], [], 0)[0]:
                    tab.wait_for_timeout(100)
                if not sys.stdin.readline():
                    raise RuntimeError("Для показа нужен интерактивный терминал")

        password=secrets.token_urlsafe(32)
        member_password=secrets.token_urlsafe(32)
        member=Account.objects.create(is_active=True)
        member.set_password(member_password)
        member.save()
        EmailIdentity.objects.create(account=member,email="guest@example.invalid",verified_at=timezone.now())
        owner = Account.objects.create(is_active=True)
        owner.set_password(password)
        owner.save()
        email = "browser@example.invalid"
        EmailIdentity.objects.create(account=owner, email=email, verified_at=timezone.now())
        staff = StaffAccess.objects.create(account=owner, factor_type="webauthn")
        for cap in ("content.view","registration.view","finance.view","finance.reconcile","pricing.manage","registration.manage",
                    "event.manage","event.publish","access.manage"):
            PermissionGrant.objects.create(staff=staff, scope_type="global", capability=cap,
                                            valid_from=timezone.now(), delegable=False)
        from apps.events.models import EventCategory
        EventCategory.objects.create(code="test", label="Тестовая категория")
        with local_https() as origin, sync_playwright() as p:
            browser = p.chromium.launch(headless=not interactive, executable_path=os.getenv("CHROMIUM_PATH", "/usr/bin/chromium"))
            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1366, "height": 844})
            page.set_default_timeout(5000)
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                       else route.abort())
            cdp = page.context.new_cdp_session(page)
            cdp.send("WebAuthn.enable")
            spec = {"options": {
                "protocol": "ctap2", "transport": "usb", "hasUserVerification": True,
                "isUserVerified": True, "automaticPresenceSimulation": True}}
            cdp.send("WebAuthn.addVirtualAuthenticator", spec)

            page.goto(origin + "/staff/login/")
            page.fill("[name=email]", email)
            page.fill("[name=password]", password)
            page.locator("main button").click()
            page.get_by_text("Создать ключ", exact=True).click()
            page.get_by_text("Подтвердить вход", exact=True).click()
            page.wait_for_url(origin + "/staff/")
            self.assertEqual(page.locator("nav.workspace-menu a").count(), 4)
            show(page,"01-staff")
            page.set_viewport_size({"width":768, "height":1024})
            show(page,"01-tablet")
            page.set_viewport_size({"width":1366,"height":844})
            first = timezone.localtime() + datetime.timedelta(hours=2)
            page.get_by_role("link", name="Создать мероприятие", exact=True).click()
            page.fill("[name=title]","Конференция «Вместе»")
            page.fill("[name=description]","Только локальная проверка")
            page.fill("[name=online_description]","Тест")
            page.fill("[name=starts_at]", first.strftime("%Y-%m-%dT%H:%M"))
            page.fill("[name=ends_at]", (first + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
            page.select_option("[name=registration_mode]","paid")
            page.get_by_text("Сохранить черновик",exact=True).click()
            page.locator("[name=confirm]").check()
            event_url=page.url
            show(page,"02-draft")
            page.get_by_text("Утвердить публикацию").click()
            page.get_by_text("Настроить регистрацию").click()
            page.locator("[name=enabled]").check()
            page.locator("[name=ticketed]").check()
            page.fill("[name=checkin_start]",(first-datetime.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M"))
            page.fill("[name=checkin_end]",(first+datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
            page.locator("[name=confirm]").check()
            page.get_by_text("Сохранить условия").click()
            page.get_by_text("Тарифы и промокоды",exact=True).click()
            page.get_by_text("Добавить тариф",exact=True).click()
            page.fill("[name=title]","Основной")
            page.fill("[name=amount]","1000.00")
            page.locator("[name=enabled]").check()
            page.locator("[name=confirm]").check()
            page.get_by_text("Сохранить условия цены").click()
            page.get_by_text("Основной",exact=True).wait_for()
            page.get_by_text("Добавить тариф",exact=True).click()
            page.fill("[name=title]","Льготный")
            page.fill("[name=amount]","500.00")
            page.locator("[name=enabled]").check()
            page.locator("[name=confirm]").check()
            page.get_by_text("Сохранить условия цены").click()
            page.get_by_text("Льготный",exact=True).wait_for()
            show(page,"02-pricing")
            page.goto(origin+"/events/")
            page.get_by_text("Конференция «Вместе»",exact=True).first.click()
            show(page,"02-public")
            public_url=page.url
            page.get_by_text("Оформить тестовый заказ").click()
            paid_start=page.url

            def guest_order(email, walkthrough=False):
                payer=browser.new_page(ignore_https_errors=True, viewport={"width":390,"height":844})
                payer.set_default_timeout(5000)
                payer.route("**/*",lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                payer.goto(paid_start)
                self.assertEqual(payer.locator(".booking-steps [aria-current]").inner_text(), "Контакты")
                self.assertTrue(payer.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                payer.fill("[name=email]",email)
                payer.fill("[name=quantity]","2")
                payer.get_by_text("Получить тестовый код").click()
                payer.locator("[name=code]").wait_for()
                self.assertEqual(payer.locator(".booking-steps [aria-current]").inner_text(), "Код")
                self.assertTrue(payer.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                payer.fill("[name=code]",mail.outbox[-1].body.split()[-1])
                payer.get_by_text("Подтвердить почту").click()
                payer.fill("[name=person-0-first_name]","Пример")
                self.assertEqual(payer.locator(".booking-steps [aria-current]").inner_text(), "Тарифы")
                self.assertTrue(payer.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                payer.fill("[name=person-0-last_name]","Проверка")
                payer.fill("[name=person-1-first_name]","Второй")
                payer.fill("[name=person-1-last_name]","Участник")
                for index, title in enumerate(("Основной","Льготный")):
                    field=payer.locator(f"[name=person-{index}-rate]")
                    field.select_option(field.locator("option",has_text=title).get_attribute("value"))
                if walkthrough:
                    show(payer, "02-rates")
                payer.get_by_text("Рассчитать стоимость").click()
                payer.get_by_text("Итого 1500,00",exact=False).wait_for()
                self.assertEqual(payer.locator(".booking-steps [aria-current]").inner_text(), "Итог")
                self.assertTrue(payer.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                if walkthrough:
                    show(payer, "02-review")
                payer.locator("[name=consent]").check()
                payer.get_by_text("Создать тестовый заказ").click()
                payer.get_by_text("Ожидается результат симулятора",exact=False).wait_for()
                return payer

            payer=guest_order("payer@example.invalid", walkthrough=True)
            self.assertEqual(database(Ticket.objects.count),0)
            show(payer,"03-pending")

            def settle(result):
                payment=Attempt.objects.get(state="pending")
                simulate(payment.pk,result)
                return check(payment.pk)

            self.assertEqual(database(lambda: settle("success")),"success")
            self.assertEqual(database(Ticket.objects.count),2)
            payer.reload()
            payer.get_by_text("Мои билеты",exact=True).click()
            show(payer,"04-two-tickets")
            payer.get_by_text("Билет участника 2",exact=True).click()
            qr=payer.locator("img.ticket-qr")
            qr.evaluate("img => img.decode()")
            ticket_image = qr.screenshot()
            show(payer,"05-ticket")
            guest = browser.new_page(ignore_https_errors=True, viewport={"width":320,"height":640})
            guest.set_default_timeout(5000)
            guest.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            guest.goto(origin+"/accounts/login/")
            guest.fill("[name=email]","guest@example.invalid")
            guest.fill("[name=password]",member_password)
            guest.locator("main button[type=submit]").first.click()
            guest.get_by_text("Мои билеты и заказы",exact=True).click()
            guest.get_by_text("Пока нет сохранённых записей.",exact=True).wait_for()
            guest.goto(origin+"/account/")
            show(guest, "account-profile")
            guest.get_by_role("link", name="Мои билеты и заказы", exact=True).click()
            guest.wait_for_url(origin+"/profile/bookings/")
            guest.goto(paid_start)
            guest.get_by_text("Продолжить с аккаунтом",exact=True).click()
            guest.fill("[name=person-0-first_name]","Тест")
            guest.fill("[name=person-0-last_name]","Участник")
            guest.get_by_text("Рассчитать стоимость").click()
            guest.locator("[name=consent]").check()
            guest.get_by_text("Создать тестовый заказ").click()
            guest.get_by_text("Ожидается результат симулятора",exact=False).wait_for()
            personal_order=guest.url
            guest.goto(origin+"/profile/bookings/")
            self.assertTrue(guest.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            guest.get_by_text("Открыть заказ от",exact=False).click()
            guest.wait_for_url(personal_order)
            def prepare_recheck():
                from django.db import connections
                try:
                    payment=Attempt.objects.get(order__account=member)
                    result=check(payment.pk)
                    simulate(payment.pk,"success")
                    return result
                finally:
                    connections.close_all()
            with ThreadPoolExecutor(1) as pool:
                self.assertEqual(pool.submit(prepare_recheck).result(),"unknown")
            page.goto(origin+"/staff/payments/")
            page.get_by_text("Проверить расхождения и задержки").click()
            show(page,"06-review")
            page.get_by_text("Сверить со статусом симулятора").click()
            page.get_by_text("Поступление подтверждено",exact=True).wait_for()
            show(page,"07-reconciled")
            page.get_by_text("К оставшимся расхождениям").click()
            page.get_by_text("Платежей нет.",exact=True).wait_for()
            guest.reload()
            guest.get_by_text("Мои билеты",exact=True).click()
            guest.get_by_text("Билет участника 1",exact=True).click()
            guest.locator("img.ticket-qr").evaluate("img => img.decode()")
            self.assertTrue(guest.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            show(guest,"08-account")

            declined=guest_order("declined@example.invalid")
            self.assertEqual(database(lambda: settle("failed")),"failed")
            declined.reload()
            declined.get_by_text("Операция завершена без оплаты.").wait_for()
            self.assertEqual(database(Ticket.objects.count),3)
            show(declined,"09-declined")
            page.goto(event_url)
            page.get_by_text("Изменить эту встречу").click()
            for field,minutes in (("start",30),("end",150)):
                page.fill(f"[name={field}]",(first+datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M"))
            page.get_by_text("Проверить последствия").click()
            page.locator("[name=confirm]").check()
            show(page,"10-move")
            page.get_by_text("Подтвердить изменение встречи").click()
            page.get_by_text("Настроить регистрацию").wait_for()
            page.goto(public_url)
            page.get_by_text("Время мероприятия изменилось.",exact=True).wait_for()
            show(page,"11-schedule")
            payer.reload()
            payer.locator("main .time").filter(has_text=(first+datetime.timedelta(minutes=30)).strftime("%H:%M")).wait_for()
            show(payer,"11-updated")
            page.set_viewport_size({"width":390,"height":844})
            page.goto(event_url)
            page.get_by_text("Назначить помощника на стойку", exact=True).click()
            assignment_url = page.url
            self.assertEqual(page.locator("[name=source_id] option").count(), 1)
            page.fill("[name=email]", "guest@example.invalid")
            page.locator("[name=confirmed]").check()
            page.get_by_text("Проверить изменение", exact=True).click()
            page.get_by_text("Подтвердить изменение", exact=True).click()
            page.get_by_text("Изменение сохранено", exact=True).wait_for()
            scanner = browser.new_page(ignore_https_errors=True, viewport={"width":390,"height":844})
            scanner.goto(origin+"/staff/login/")
            scanner.fill("[name=email]", "guest@example.invalid")
            scanner.fill("[name=password]", member_password)
            scanner.locator("main button").click()
            secret = scanner.locator("main code").inner_text().strip()
            scanner.fill("[name=code]", pyotp.TOTP(secret).now())
            scanner.get_by_text("Подтвердить", exact=True).click()
            scanner.get_by_role("link", name="Открыть стойку · Конференция «Вместе»").click()
            scanner.wait_for_url(origin+"/manage/events/*/desk/")
            for name,label in (("12-entry","Вход отмечен"),("13-repeat","Вход уже отмечен")):
                scanner.locator("#camera").wait_for(state="visible")
                scanner.locator("#camera-photo").set_input_files({
                    "name": "ticket.png", "mimeType": "image/png", "buffer": ticket_image,
                })
                scanner.get_by_text(label,exact=True).wait_for()
                show(scanner,name)
            desk_url = scanner.url
            page.goto(assignment_url)
            page.fill("[name=email]", "guest@example.invalid")
            page.select_option("[name=revoke]", "1")
            page.select_option("[name=reason]", "ended")
            page.locator("[name=confirmed]").check()
            page.get_by_text("Проверить изменение", exact=True).click()
            page.get_by_text("Подтвердить изменение", exact=True).click()
            page.get_by_text("Изменение сохранено", exact=True).wait_for()
            self.assertEqual(scanner.goto(desk_url).status, 403)
            page.goto(event_url)
            page.get_by_text("Настроить регистрацию").click()
            page.get_by_text("Список участников").click()
            page.get_by_text("Участники · 3").wait_for()
            show(page,"14-people")
            page.set_viewport_size({"width":1366,"height":844})
            page.goto(event_url)
            page.get_by_text("Платежи и сверка", exact=True).click()
            page.get_by_text("Подтверждённые заказы · 2", exact=False).wait_for()
            show(page,"15-payments")
            browser.close()
