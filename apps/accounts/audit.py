"""Read-only, bounded journal. Never render arbitrary diagnostic payloads."""
from datetime import datetime, timedelta

from django import forms
from django.core import signing
from django.db.models import F, Q
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.content.models import CoverAudit
from .grants import REASONS
from .mfa import audit, current_grants
from .models import GrantAudit, SecurityEvent, SupportAudit
from .policy import valid_session
from .staff import protected, session_id

ACTIONS = {
    "cover.add":"Загрузка обложки", "cover.remove":"Удаление обложки из черновика",
    "cover.withdraw":"Отзыв прав на обложку",
    "profile.delete": "Удаление профиля владельцем", "profile.delete.denied": "Отказ в удалении профиля",
    "support.lookup":"Проверка аккаунта","support.block":"Блокировка входа","support.unblock":"Разблокировка входа",
    "grant.issue": "Выдача разрешения", "grant.revoke": "Отзыв разрешения",
    "grant.confirm.denied": "Отказ в изменении разрешений",
    "password.reset": "Восстановление пароля",
    "staff.factor.enrolled": "Подключение TOTP", "staff.factor.unavailable": "Фактор недоступен",
    "staff.login": "Вход сотрудника", "staff.mfa.denied": "Отказ при проверке TOTP",
    "staff.passkey.denied": "Отказ при проверке ключа", "staff.passkey.registered": "Регистрация ключа",
    "staff.passkey.start": "Начало проверки ключа", "staff.primary": "Проверка пароля",
    "staff.setup.start": "Начало подключения TOTP", "staff.logout": "Выход сотрудника",
    "staff.session.revoke": "Завершение сеанса", "staff.session.all": "Завершение всех сеансов",
    "staff.session.denied": "Отказ в завершении сеанса",
    "staff.codes.generate": "Выпуск резервных кодов", "staff.codes.revoke": "Отзыв резервных кодов",
    "staff.codes.denied": "Отказ в управлении резервными кодами",
    "staff.recovery.denied": "Отказ при восстановлении TOTP",
    "staff.recovery.started": "Начало замены TOTP", "staff.recovery.completed": "Замена TOTP",
    "staff.key.add": "Подключение дополнительного ключа", "staff.key.revoke": "Отзыв ключа",
    "staff.key.denied": "Отказ в изменении ключей",
    "audit.read": "Просмотр журнала",
}
FAILURES = {name for name in ACTIONS if name.endswith((".denied", ".unavailable"))}
GRANTS = {"grant.issue", "grant.revoke"}
SCOPES = {"global": "Весь сайт", "event": "Событие", "occurrence": "Проведение"}
PAGE = 25


class Filters(forms.Form):
    journal = forms.ChoiceField(label="Журнал", choices=[("access", "Разрешения"), ("security", "Безопасность"), ("support", "Поддержка"), ("cover","Обложки")])
    days = forms.TypedChoiceField(label="Период", coerce=int, choices=[(1, "Сутки"), (7, "7 дней"), (30, "30 дней")])
    action = forms.ChoiceField(label="Действие", required=False,
                               choices=[("", "Все действия"), *ACTIONS.items()])
    actor = forms.UUIDField(label="Идентификатор сотрудника или аккаунта", required=False)
    image = forms.UUIDField(label="Идентификатор изображения (только для обложек)", required=False)
    scope = forms.ChoiceField(label="Область разрешения", required=False,
                              choices=[("", "Все области"), *SCOPES.items()])
    outcome = forms.ChoiceField(label="Результат", required=False,
                                choices=[("", "Все"), ("ok", "Выполнено"), ("failed", "Отказ или ошибка")])


    def clean(self):
        data = super().clean()
        if data.get("image") and data.get("journal") != "cover":
            self.add_error("image", "Выберите журнал обложек.")
        return data


def read_page(session, filters, cursor, now):
    access = filters["journal"] == "access"
    cover = filters["journal"] == "cover"
    support = filters["journal"] == "support"
    key = [str(filters[name] or "") for name in Filters.base_fields]
    rows = GrantAudit.objects.all() if access else SecurityEvent.objects.filter(action__in=ACTIONS.keys() - GRANTS)
    if support:
        rows = SupportAudit.objects.annotate(occurred_at=F("created_at"))
    if cover:
        rows = CoverAudit.objects.all()
        if filters["image"]:
            rows = rows.filter(Q(image=filters["image"]) | Q(replaced=filters["image"]))
    if cursor:
        try:
            values, stamp, pk = signing.loads(cursor, salt=f"staff.audit.{session.pk}", max_age=600)
        except signing.BadSignature:
            raise Http404
        if key != values:
            raise Http404
        before = datetime.fromisoformat(stamp)
        rows = rows.filter(Q(occurred_at__lt=before) | Q(occurred_at=before, pk__lt=pk))
    rows = rows.filter(occurred_at__gte=now - timedelta(days=filters["days"]), occurred_at__lte=now)
    action, scope, outcome = filters["action"], filters["scope"], filters["outcome"]
    if filters["actor"]:
        rows = rows.filter(**{"actor" if access or support or cover else "subject": filters["actor"]})
    if support or cover:
        prefix = filters["journal"] + "."
        if scope or outcome == "failed" or (action and not action.startswith(prefix)):
            rows = rows.none()
        elif action:
            rows = rows.filter(action=action.removeprefix(prefix))
    elif access:
        if outcome == "failed" or (action and action not in GRANTS):
            rows = rows.none()
        if action:
            rows = rows.filter(revoked=action == "grant.revoke")
        if scope:
            rows = rows.filter(scope_type=scope)
    else:
        if scope:
            rows = rows.none()
        if action:
            rows = rows.filter(action=action)
        if outcome:
            rows = rows.filter(action__in=FAILURES) if outcome == "failed" else rows.exclude(action__in=FAILURES)
    records = list(rows.order_by("-occurred_at", "-pk")[:PAGE + 1])
    next_page = None
    if len(records) > PAGE:
        last = records[PAGE - 1]
        next_page = signing.dumps([key, last.occurred_at.isoformat(), str(last.pk)], salt=f"staff.audit.{session.pk}")
    result = []
    for row in records[:PAGE]:
        if cover:
            code = "cover." + row.action
            owner, reference = next((label, value) for label,value in (
                ("Объявление", row.announcement_id), ("Мероприятие", row.event_id),
                ("Группа", row.group_id), ("Служение", row.ministry_id)) if value is not None)
            item = dict(actor=row.actor,owner=owner,reference=reference,generation=row.generation,
                        image=row.image,replaced=row.replaced)
        elif support:
            code = "support." + row.action
            item = dict(actor=row.actor, recipient=row.subject, support=True,
                        reason={"security": "Проверка безопасности", "help": "Запрос владельца"}[row.reason])
        elif access:
            code = "grant.revoke" if row.revoked else "grant.issue"
            item = dict(actor=row.actor, recipient=row.recipient, capability=row.capability,
                        scope=SCOPES.get(row.scope_type), ref=row.scope_ref, until=row.until,
                        reason=REASONS.get(row.reason), grant=row.grant_ref)
        else:
            code = row.action
            item = dict(actor=row.subject)
        result.append(dict(item, when=row.occurred_at, label=ACTIONS[code], failed=code in FAILURES))
    audit(session.staff.account, "audit.read")
    return result, next_page


@protected
@require_http_methods(["GET", "POST"])
def journal(request):
    now = timezone.now()
    session = valid_session(session_id(request), now, high_risk=True)
    if (not session or session.method != "webauthn" or
            not current_grants(session.staff, now).filter(capability="audit.view", scope_type="global").exists()):
        raise Http404
    form = Filters(request.POST if request.method == "POST" else {"journal": "access", "days": 7})
    context = {"form": form}
    if form.is_valid():
        context["rows"], context["cursor"] = read_page(session, form.cleaned_data, request.POST.get("cursor"), now)
    return render(request, "accounts/audit.html", context)
