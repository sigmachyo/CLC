import hashlib
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.accounts.editorial import editor
from apps.accounts.models import Account, StaffAccess, PermissionGrant
from apps.accounts.verification import _require_sandbox
from .models import Page, PageAudit, PageBlock, PageRevision, PageSchedule

CAPS = ("content.view", "content.edit", "content.publish")
FIELDS = ("position", "kind", "heading", "text", "hidden")


HOME_SECTIONS = {
    "service":"Ближайшее богослужение",
    "notices":"Актуальные объявления",
    "events":"Ближайшие мероприятия",
    "welcome":"Впервые у нас?",
    "life":"Жизнь церкви",
}


def ordered_home_blocks(blocks):
    by_kind = {block["kind"]: block for block in blocks}
    return [by_kind[kind] for kind in HOME_SECTIONS if kind in by_kind]


def home_defaults():
    return dict(title="Церковь Христианской Жизни",
          body="Собираемся вместе, чтобы молиться, петь и читать Библию. Будем рады познакомиться.",
        blocks=[dict(position=i,kind=k,heading=v,hidden=False,
            text="Узнайте, как проходит знакомство с церковью и как нас найти." if k=="welcome" else "")
            for i,(k,v) in enumerate(HOME_SECTIONS.items(),1)])


def snapshot(revision):
    return {**({"alpha_event_id":revision.alpha_event_id} if revision.alpha_event_id else {}),
            "title": revision.title, "body": revision.body,
            "blocks": [{k: getattr(block, k) for k in FIELDS} for block in revision.blocks.all()]}


def checksum(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate(code, data, *, publishing=False):
    if not data["title"].strip() or len(data["title"]) > 200 or len(data["body"]) > 30000:
        raise ValidationError("Проверьте заголовок и длину текста.")
    if publishing and not data["body"].strip():
        raise ValidationError("Перед публикацией добавьте вводный текст.")
    if data.get("alpha_event_id") is not None:
        from apps.events.models import Event
        if code!="alpha" or not Event.objects.filter(pk=data["alpha_event_id"],status="published").exists():
            raise ValidationError("Выберите опубликованное мероприятие для Альфа-курса.")
    if code=="home":
        if len(data["blocks"])!=5 or {b["kind"] for b in data["blocks"]}!=set(HOME_SECTIONS):
            raise ValidationError("Каждый из пяти разделов главной должен присутствовать один раз.")
        if len(data["title"])>100 or len(data["body"])>350:
            raise ValidationError("В приглашении допустимо 100 знаков заголовка и 350 знаков текста.")
    if len(data["blocks"]) > 12:
        raise ValidationError("Допустимо до 12 блоков.")
    for pos, item in enumerate(data["blocks"], 1):
        block = PageBlock(**item)
        block.full_clean(exclude=["revision"], validate_unique=False)
        if block.position != pos or not block.heading.strip():
            raise ValidationError("Проверьте порядок и заголовки блоков.")
        if block.kind in HOME_SECTIONS:
            if code!="home" or len(block.text)>350:
                raise ValidationError("Проверьте раздел главной и длину описания.")
            continue
        if block.kind == "visit" and code != "about":
            raise ValidationError("Приглашение доступно на странице «О церкви».")
        if block.kind != "visit" and not block.text.strip():
            raise ValidationError("Введите текст блока.")


def record(page, revision, actor, action, reason):
    page.generation += 1
    page.save(update_fields=["generation", "published_revision"])
    PageAudit.objects.create(revision=revision, actor=actor, action=action,
                             generation=page.generation, checksum=revision.checksum, reason=reason)


def publish(page, revision, now):
    revision.working = False
    revision.published_at = now
    revision.save(update_fields=["working", "published_at"])
    page.published_revision = revision


def checked_snapshot(revision):
    data = snapshot(revision)
    if revision.checksum and revision.checksum != checksum(data):
        raise ValidationError("Содержимое версии изменилось. Нужна проверка.")
    return data


@transaction.atomic
def change(key, code, generation, action, *, data=None, version=None, due=None):
    if code not in Page.Code.values or action not in ("save", "restore", "publish", "hide", "schedule", "cancel"):
        raise ValidationError("Неизвестная операция.")
    cap = "content.edit" if action in ("save", "restore") else "content.publish"
    session, grants = editor(key, [cap], write=True)
    actor = session.staff.account.public_id
    page, _ = Page.objects.select_for_update().get_or_create(code=code)
    if page.generation != generation:
        raise ValidationError("Страница изменилась. Сохраните свой текст отдельно и обновите страницу.")
    now = timezone.now()
    schedule = PageSchedule.objects.filter(page=page).first()
    draft = page.revisions.filter(working=True).first()
    if action in ("save", "restore"):
        source = None
        if action == "restore":
            previous = page.revisions.filter(version_number=version, working=False, pageschedule__isnull=True).first()
            if not previous:
                raise ValidationError("Версия не найдена.")
            data = checked_snapshot(previous)
            source = version
        validate(code, data)
        digest = checksum(data)
        if draft and draft.checksum == digest and (not source or draft.source_version == source):
            return draft
        if not draft:
            last = page.revisions.aggregate(last=Max("version_number"))["last"] or 0
            draft = PageRevision(page=page, version_number=last + 1,
                                 source_version=page.published_revision.version_number if page.published_revision else None,
                                 working=True)
        if source:
            draft.source_version = source
        draft.alpha_event_id=data.get("alpha_event_id")
        draft.title, draft.body = data["title"], data["body"]
        draft.author, draft.checksum = actor, digest
        draft.save()
        draft.blocks.all().delete()
        PageBlock.objects.bulk_create([PageBlock(revision=draft, **item) for item in data["blocks"]])
        revision = draft
    elif action in ("publish", "schedule"):
        if schedule or not draft or draft.version_number != version:
            raise ValidationError("Проверьте номер черновика и наличие запланированной публикации.")
        validate(code, checked_snapshot(draft), publishing=True)
        revision = draft
        if action == "schedule":
            grant = grants[cap]
            if not due or timezone.is_naive(due) or due <= now or (grant.valid_until and due >= grant.valid_until):
                raise ValidationError("Укажите будущее время в пределах срока разрешения.")
            draft.working = False
            draft.save(update_fields=["working"])
            PageSchedule.objects.create(page=page, revision=draft, due=due, grant=grant,
                                        grant_version=grant.revision, access_version=session.access_version)
        else:
            publish(page, draft, now)
    elif action == "cancel":
        if not schedule:
            raise ValidationError("Запланированная публикация отсутствует.")
        revision = schedule.revision
        schedule.delete()

    else:
        if not page.published_revision_id:
            raise ValidationError("Нет опубликованной версии.")
        revision = page.published_revision
        if schedule:
            record(page, schedule.revision, actor, "cancel", "hide")
            schedule.delete()
        page.published_revision = None
    record(page, revision, actor, action, "editor")
    return revision


@transaction.atomic
def activate(schedule_id):
    _require_sandbox()
    ref = PageSchedule.objects.filter(pk=schedule_id).values_list(
        "grant__staff__account_id", "page_id").first()
    if not ref:
        return False
    owner = Account.objects.select_for_update().get(pk=ref[0])
    staff = StaffAccess.objects.select_for_update().get(account=owner)
    page = Page.objects.select_for_update().get(pk=ref[1])
    now = timezone.now()
    schedule = PageSchedule.objects.filter(pk=schedule_id, page=page, due__lte=now).first()
    if not schedule:
        return False
    grant = PermissionGrant.objects.filter(pk=schedule.grant_id, staff=staff, capability="content.publish",
        scope_type="global", revision=schedule.grant_version, revoked_at=None, valid_from__lte=now).first()
    revision = schedule.revision
    reason = "due"
    if (not grant or (grant.valid_until and grant.valid_until <= now) or staff.status != "active"
            or staff.access_version != schedule.access_version or not owner.is_active
            or not owner.emails.filter(verified_at__isnull=False).exists()):
        reason = "permission"
    elif revision.page_id != page.pk or revision.working or revision.published_at:
        reason = "revision"
    else:
        try:
            validate(page.code, checked_snapshot(revision), publishing=True)
        except ValidationError:
            reason = "invalid"
    if reason == "due":
        publish(page, revision, now)
    record(page, revision, owner.public_id, "activate" if reason == "due" else "blocked", reason)
    schedule.delete()
    return reason == "due"
