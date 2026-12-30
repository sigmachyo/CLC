"""A single ticket per A4 page. No browser, remote assets or temporary PDF files."""
from io import BytesIO
from threading import Lock

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from .tickets import qr

_render_lock=Lock()


def pdf(ticket):
    person=ticket.participant
    meeting=person.booking.admission.occurrence
    image=qr(ticket)
    with _render_lock:
        if "TicketSans" not in pdfmetrics.getRegisteredFontNames():
            font_path = settings.VERSE_FONT_DIR / settings.VERSE_SANS_FONT_NAME
            pdfmetrics.registerFont(TTFont("TicketSans", str(font_path)))
        output=BytesIO()
        sheet=Canvas(output,pagesize=A4,pageCompression=1)
        sheet.setTitle("kclc")
        sheet.setFillColorRGB(.07,.16,.26)
        sheet.rect(0,735,A4[0],110,stroke=0,fill=1)
        sheet.setFillColorRGB(1,1,1)
        sheet.setFont("TicketSans",20)
        sheet.drawString(40,785,"kclc    /    Тестовый билет")
        sheet.setFont("TicketSans",12)
        sheet.drawString(40,757,"№ "+ticket.number)
        sheet.setFillColorRGB(.07,.16,.26)
        sheet.setFont("TicketSans",13)
        y=705
        place=meeting.public_location
        for line in (meeting.event.title,timezone.localtime(meeting.effective_start_at).strftime("%d.%m.%Y %H:%M")+" · Красноярск",
                     f"{place.name} · {place.public_address}" if place else "Онлайн" if meeting.event.online_description else "Место уточняется",
                     person.line.title if hasattr(person,"line") else "Бесплатно",f"{person.first_name} {person.last_name}".strip()):
            line=" ".join(line.split())
            while line:
                n=min(len(line),90)
                while n and pdfmetrics.stringWidth(line[:n],"TicketSans",13)>510:
                    n-=1
                if not n or y<365:
                    raise ValidationError("Для печати используйте страницу билета.")
                sheet.drawString(40,y,line[:n])
                line=line[n:].lstrip()
                y-=18
            y-=6
        sheet.drawImage(ImageReader(BytesIO(image)),161,78,width=273,height=273)
        sheet.setFont("TicketSans",11)
        sheet.drawCentredString(A4[0]/2,48,"Покажите QR на входе. Не публикуйте его в открытом доступе.")
        sheet.showPage()
        sheet.save()
        return output.getvalue()
