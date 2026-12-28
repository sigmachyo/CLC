"""Per-participant credentials. Only the server can recover an active QR for reprinting."""
import hashlib
from io import BytesIO
import re
import secrets

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.utils import timezone
import qrcode

from apps.accounts.editorial import editor
from .models import Ticket, TicketAudit, Admission
from .services import guard, meeting_lock
from .recovery import owned


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def mint(ticket,action):
    token="K1."+secrets.token_urlsafe(32)
    ticket.token_digest=digest(token)
    ticket.encrypted_token=Fernet(settings.TICKET_KEY).encrypt(token.encode("ascii"))
    ticket.save()
    TicketAudit.objects.create(ticket=ticket,generation=ticket.generation,action=action)


def issue(participants):
    for person in participants:
        mint(Ticket(participant=person,number=secrets.token_hex(8).upper()),"issue")


def revoke(person):
    ticket=Ticket.objects.select_for_update().filter(participant=person).first()
    if not ticket or ticket.revoked_at:
        return
    if ticket.checked_at:
        raise ValidationError("Вход уже отмечен. Обратитесь на стойку.")
    ticket.revoked_at=timezone.now()
    ticket.encrypted_token=b""
    ticket.save()
    TicketAudit.objects.create(ticket=ticket,generation=ticket.generation,action="revoke")


def authorized(browser,account=None):
    guard()
    return Ticket.objects.filter(participant__booking__in=owned(browser,account)).select_related(
        "participant__booking__admission__occurrence__event__default_location",
        "participant__booking__admission__occurrence__location_override")


def cleared(person,mode):
    if mode=="free":
        return True
    if mode!="paid" or not settings.ENABLE_FINANCE_SANDBOX:
        return False
    from apps.billing.models import OrderLine
    return OrderLine.objects.filter(registration=person,order__booking_id=person.booking_id,
        order__state="confirmed").exists()


def usable(ticket):
    policy=ticket.participant.booking.admission
    meeting=policy.occurrence
    return (not ticket.revoked_at and not ticket.participant.cancelled_at and not ticket.checked_at and
        policy.ticketed and meeting.schedule_state=="scheduled" and meeting.event.status=="published"
        and cleared(ticket.participant,meeting.event.registration_mode) and timezone.now()<policy.checkin_end)


def qr(ticket):
    if not usable(ticket):
        raise PermissionDenied
    try:
        token=Fernet(settings.TICKET_KEY).decrypt(bytes(ticket.encrypted_token)).decode("ascii")
    except InvalidToken:
        raise ValidationError("Билет недоступен. Обратитесь на стойку.")
    if digest(token)!=ticket.token_digest:
        raise PermissionDenied
    image=qrcode.make(token,box_size=10,border=4)
    output=BytesIO()
    image.save(output,format="PNG")
    return output.getvalue()


@transaction.atomic
def rotate(pk,browser,version,account=None):
    initial=authorized(browser,account).filter(pk=pk).first()
    if not initial:
        raise PermissionDenied
    meeting_lock(initial.participant.booking.admission.occurrence)
    ticket=authorized(browser,account).select_for_update(of=("self",)).get(pk=pk)
    if ticket.generation!=version or not usable(ticket):
        raise ValidationError("Билет изменился или недействителен.")
    ticket.generation+=1
    mint(ticket,"rotate")
    return ticket


@transaction.atomic
def scan(key,occurrence,token):
    guard()
    session,_=editor(key,["checkin.scan"],write=True,event_id=occurrence.event_id,occurrence_id=occurrence.pk)
    if not re.fullmatch(r"K1\.[a-zA-Z0-9_-]{43}",token):
        return "invalid",None
    row=meeting_lock(occurrence)
    policy=Admission.objects.select_for_update().filter(occurrence=row,ticketed=True).first()
    now=timezone.now()
    if (not policy or row.event.status!="published" or row.schedule_state!="scheduled" or
            row.event.registration_mode not in ("free","paid") or not policy.checkin_start<=now<policy.checkin_end):
        return "closed",None
    ticket=Ticket.objects.select_for_update(of=("self",)).select_related("participant").filter(
        token_digest=digest(token)).first()
    if not ticket:
        return "invalid",None
    if ticket.participant.booking.admission_id!=policy.pk:
        return "other",None
    if ticket.revoked_at or ticket.participant.cancelled_at or not cleared(ticket.participant,row.event.registration_mode):
        return "revoked",None
    if ticket.checked_at:
        return "used",ticket
    ticket.checked_at=now
    ticket.checked_by=session.staff.account.public_id
    ticket.save(update_fields=["checked_at","checked_by"])
    TicketAudit.objects.create(ticket=ticket,generation=ticket.generation,actor=ticket.checked_by,action="enter")
    return "entered",ticket
