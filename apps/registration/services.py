"""Isolated guest registration. Lock order: authorization, event, occurrence, admission, proof, booking."""
from datetime import timedelta
import hmac
import secrets
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from apps.core.otp import queue
from django.db import transaction
from django.utils import timezone

from apps.accounts.editorial import editor
from apps.accounts.verification import _require_sandbox, _digest, _take_bucket, normalize_email
from apps.events.models import Event, EventOccurrence
from .models import Admission, GuestProof, Booking, Registration, RegistrationAudit

TERMS = "synthetic-rc3-1"


def guard():
    _require_sandbox()
    if not settings.ENABLE_REGISTRATION_SANDBOX:
        raise PermissionDenied


def owner(browser):
    if not isinstance(browser,UUID):
        raise PermissionDenied
    return _digest("guest-browser",browser)


def meeting_lock(occurrence):
    event = Event.objects.select_for_update().get(pk=occurrence.event_id)
    row = EventOccurrence.objects.select_for_update().get(pk=occurrence.pk,event=event)
    row.event = event
    return row


def active_count(admission):
    return Registration.objects.filter(booking__admission=admission,cancelled_at=None).count()


def registration_status(admission, quantity=1, *, paid=False):
    now = timezone.now()
    row = admission.occurrence
    expected_mode = "paid" if paid else "free"
    if (row.event.status != "published" or row.event.registration_mode != expected_mode
            or row.schedule_state != "scheduled" or not admission.enabled or not 1 <= quantity <= admission.per_booking):
        return "unavailable"
    if now >= admission.closes_at or now >= row.effective_start_at:
        return "closed"
    if now < admission.opens_at:
        return "upcoming"
    reserved = 0
    if paid:
        if not settings.ENABLE_FINANCE_SANDBOX:
            return "unavailable"
        from apps.billing.checkout import reserved_count
        if not admission.rates.filter(enabled=True,starts__lte=now,ends__gt=now).exists():
            return "unavailable"
        if admission.capacity is not None:
            reserved = reserved_count(admission)
    if admission.capacity is not None and active_count(admission) + reserved + quantity > admission.capacity:
        return "full"
    return "open"


def available(admission, quantity=1, *, paid=False):
    return registration_status(admission, quantity, paid=paid) == "open"


@transaction.atomic
def configure(key,occurrence,version,*,enabled,named,capacity,per_booking,opens_at,closes_at,
              ticketed=False,checkin_start=None,checkin_end=None,on_site=False):
    guard()
    session,_ = editor(key,["registration.manage"],write=True,event_id=occurrence.event_id)
    row = meeting_lock(occurrence)
    paid=row.event.registration_mode=="paid" and settings.ENABLE_FINANCE_SANDBOX
    if row.event.status!="published" or row.schedule_state!="scheduled" or (row.event.registration_mode!="free" and not paid):
        raise ValidationError("Выберите опубликованную встречу с регистрацией.")
    if paid and (not named or not ticketed or on_site):
        raise ValidationError("В платном тесте нужна именная запись с билетами, без расчёта на стойке.")
    policy = Admission.objects.select_for_update().filter(occurrence=row).first()
    if (policy.generation if policy else 0)!=version:
        raise ValidationError("Условия изменились. Обновите страницу.")
    if closes_at>row.effective_start_at or opens_at>=closes_at:
        raise ValidationError("Запись должна закончиться не позже начала встречи.")
    if policy and paid and policy.orders.filter(state__in=["pending","review"]).exists():
        raise ValidationError("Сначала завершите сверку незакрытых заказов.")
    if policy and policy.bookings.exists():
        if policy.ticketed!=ticketed or policy.named!=named or (capacity is not None and capacity<active_count(policy)):
            raise ValidationError("Учитывайте имеющиеся регистрации и тип анкеты.")
    policy = policy or Admission(occurrence=row)
    policy.generation=version+1
    policy.enabled,policy.named,policy.capacity = enabled,named,capacity
    policy.per_booking,policy.opens_at,policy.closes_at = per_booking,opens_at,closes_at
    policy.on_site=on_site
    policy.ticketed,policy.checkin_start,policy.checkin_end=ticketed,checkin_start,checkin_end
    policy.full_clean()
    policy.save()
    if ticketed and enabled and session.method == "webauthn":
        from apps.accounts.mfa import current_grants
        from apps.accounts.models import PermissionGrant
        now = timezone.now()
        authority = current_grants(session.staff, now).filter(capability="access.manage", scope_type="global").first()
        if authority and checkin_end > now:
            until = min(checkin_end, authority.valid_until) if authority.valid_until else checkin_end
            grant, created = PermissionGrant.objects.get_or_create(
                staff=session.staff, capability="checkin.scan", scope_type="occurrence", occurrence=row,
                revoked_at=None, defaults={"delegable": True, "valid_from": now, "valid_until": until,
                                          "granted_by": session.staff.account},
            )
            if (not created and grant.delegable and grant.granted_by_id == session.staff.account_id
                    and grant.valid_until != until):
                grant.valid_until = until
                grant.revision += 1
                grant.save(update_fields=["valid_until", "revision"])
    RegistrationAudit.objects.create(admission=policy,generation=policy.generation,action="configure",
                                    actor=session.staff.account.public_id)
    return policy


@transaction.atomic
def request_code(admission,browser,email,quantity):
    guard()
    email=normalize_email(email)
    if not email.endswith("@example.invalid"):
        raise ValidationError("Для теста используйте адрес в домене example.invalid.")
    if not available(admission,quantity,paid=admission.occurrence.event.registration_mode=="paid"):
        raise ValidationError("Запись закрыта или недостаточно мест.")
    now=timezone.now()
    digest=owner(browser)
    for scope,limit,seconds in (("global",60,60),("email:"+email,5,3600),("browser:"+digest,1,60)):
        if not _take_bucket(_digest("guest-rate",scope),now,limit,timedelta(seconds=seconds)):
            return None
    GuestProof.objects.filter(owner_digest=digest,verified_at=None).update(expires_at=now,verifier="",email="")
    code=f"{secrets.randbelow(100000000):08d}"
    proof=GuestProof(admission=admission,generation=admission.generation,owner_digest=digest,
                     occurrence_revision=admission.occurrence.revision,email=email,quantity=quantity,
                     expires_at=now+timedelta(minutes=10))
    proof.verifier=_digest("guest-code",proof.pk,digest,code)
    proof.save()
    queue(proof, code)
    return proof.pk


@transaction.atomic
def verify(pk,browser,code):
    guard()
    proof=GuestProof.objects.select_for_update().filter(pk=pk,owner_digest=owner(browser),
        used_at=None,verified_at=None,failures__lt=5,expires_at__gt=timezone.now()).first()
    if not proof:
        return False
    if not hmac.compare_digest(proof.verifier,_digest("guest-code",pk,proof.owner_digest,code)):
        proof.failures+=1
        if proof.failures>=5:
            proof.verifier=proof.email=""
        proof.save()
        return False
    proof.verified_at=timezone.now()
    proof.expires_at=proof.verified_at+timedelta(minutes=20)
    proof.verifier=""
    proof.save()
    return True


@transaction.atomic
def complete(pk,browser,participants,*,consent,account=None):
    guard()
    if consent!=TERMS:
        raise ValidationError("Подтвердите тестовые условия.")
    digest=owner(browser)
    initial=GuestProof.objects.select_related("admission__occurrence").filter(pk=pk,owner_digest=digest).first()
    if not initial:
        raise PermissionDenied
    from .account_checkout import check_owner
    check_owner(initial,account,lock=True)
    row=meeting_lock(initial.admission.occurrence)
    policy=Admission.objects.select_for_update().get(pk=initial.admission_id)
    policy.occurrence=row
    proof=GuestProof.objects.select_for_update().filter(pk=pk,owner_digest=digest).first()
    if not proof:
        raise ValidationError("Повторите подтверждение почты.")
    now=timezone.now()
    if proof.used_at:
        return Booking.objects.get(operation=pk,owner_digest=digest)
    if not proof.verified_at or proof.expires_at<=now:
        raise ValidationError("Повторите подтверждение почты.")
    if (proof.generation!=policy.generation or proof.occurrence_revision!=row.revision or
            not available(policy,proof.quantity)):
        raise ValidationError("Условия изменились или мест больше нет. Начните заново.")
    if len(participants)!=proof.quantity:
        raise ValidationError("Количество участников изменилось.")
    booking=Booking.objects.create(operation=pk,admission=policy,email=proof.email,verified_at=proof.verified_at,
        owner_digest=digest,access_until=now if proof.account_id else now+timedelta(minutes=30),terms_version=TERMS)
    if proof.account_id:
        from .models import AccountBooking
        AccountBooking.objects.create(account_id=proof.account_id,booking=booking,verified_at=proof.verified_at)
    registrations=[]
    for i,person in enumerate(participants,1):
        first,last=(person.get("first_name","").strip(),person.get("last_name","").strip())
        if policy.named and (not first or not last or max(len(first),len(last))>80):
            raise ValidationError("Укажите имя и фамилию для каждого участника.")
        registrations.append(Registration(booking=booking,position=i,first_name=first if policy.named else "",
                                          last_name=last if policy.named else ""))
    Registration.objects.bulk_create(registrations)
    if policy.ticketed:
        from .tickets import issue
        issue(registrations)
    proof.used_at=now
    proof.email=""
    proof.save()
    RegistrationAudit.objects.create(admission=policy,generation=policy.generation,action="confirm",booking=booking)
    return booking


@transaction.atomic
def cancel(booking_id,participant_id,browser,account=None):
    guard()
    from .recovery import owned
    initial=owned(browser,account).filter(pk=booking_id).first()
    if not initial:
        raise PermissionDenied
    row=meeting_lock(initial.admission.occurrence)
    policy=Admission.objects.select_for_update().get(pk=initial.admission_id)
    booking=Booking.objects.select_for_update().get(pk=booking_id)
    participant=booking.participants.select_for_update().filter(pk=participant_id).first()
    if not participant or not owned(browser,account).filter(pk=booking.pk).exists():
        raise PermissionDenied
    if participant.cancelled_at:
        return
    if row.event.registration_mode!="free" or not row.effective_start_at or row.effective_start_at<=timezone.now():
        raise ValidationError("Самостоятельная отмена недоступна.")
    from .tickets import revoke
    revoke(participant)
    participant.cancelled_at=timezone.now()
    participant.save(update_fields=["cancelled_at"])
    RegistrationAudit.objects.create(admission=policy,generation=policy.generation,action="cancel",booking=booking,
                                    participant=participant)


@transaction.atomic
def roster(key, occurrence, page):
    from django.core.paginator import Paginator
    from .models import RosterRead
    guard()
    session, _ = editor(key, ["registration.view"], write=True, event_id=occurrence.event_id)
    row = meeting_lock(occurrence)
    if row.event.registration_mode != "free" and not (
            row.event.registration_mode == "paid" and settings.ENABLE_FINANCE_SANDBOX):
        raise PermissionDenied
    policy = Admission.objects.get(occurrence=row)
    participants = Registration.objects.filter(
        booking__admission=policy, cancelled_at=None
    ).order_by("last_name", "first_name", "pk").values(
        "first_name", "last_name", "ticket__number", "ticket__checked_at", "ticket__revoked_at")
    result = Paginator(participants, 30).get_page(page)
    result.object_list = list(result.object_list)
    RosterRead.objects.create(admission=policy, actor=session.staff.account.public_id,
                              page=result.number, shown=len(result))
    return row, result
