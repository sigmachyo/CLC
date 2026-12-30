"""Private 4:5 export. No downloads or image processing in public request handlers."""
import os
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont

from .models import VerseDay
from .verses import lock_calendar

PALETTES = (("#142943","#f7eee1","#efbf80"),("#f2e7d7","#243a36","#875439"),("#213e3b","#fff5dd","#9cd5bb"))


def block(draw, text, font, width):
    lines = []
    line = ""
    for word in text.split():
        if draw.textlength(word,font=font)>width:
            return []
        joined = (line+" "+word).strip()
        if draw.textlength(joined,font=font)>width:
            lines.append(line)
            line = word
        else:
            line = joined
    return lines+[line] if line else []


def export(item):
    bg, ink, accent = PALETTES[item.day.toordinal()%len(PALETTES)]
    image = Image.new("RGB",(1080,1350),bg)
    draw = ImageDraw.Draw(image)
    sans = str(settings.VERSE_FONT_DIR / settings.VERSE_SANS_FONT_NAME)
    serif = str(settings.VERSE_FONT_DIR / settings.VERSE_SERIF_FONT_NAME)
    caption = ImageFont.truetype(sans,30)
    draw.text((86,85),"kclc    /    СТИХ ДНЯ",font=caption,fill=accent)
    draw.text((994,85),item.day.strftime("%d.%m.%Y"),font=caption,fill=accent,anchor="ra")
    draw.line((86,160,994,160),fill=accent,width=2)
    verse = item.verse
    for size in range(72,31,-2):
        font = ImageFont.truetype(serif,size)
        lines = block(draw,verse.text,font,900)
        if lines and len(lines)*size*1.35<=770:
            break
    else:
        raise ValueError("Text does not fit the approved range")
    y = 565-len(lines)*size*1.35/2
    for line in lines:
        draw.text((86,y),line,font=font,fill=ink)
        y += size*1.35
    draw.line((86,984,230,984),fill=accent,width=4)
    y = 1020
    for text in (verse.reference,verse.translation,verse.attribution):
        lines = block(draw,text,caption,900)
        if not lines or y+len(lines)*40>1290:
            raise ValueError("Attribution does not fit")
        for line in lines:
            draw.text((86,y),line,font=caption,fill=accent)
            y += 40
    stream = BytesIO()
    image.save(stream,format="JPEG",quality=90,optimize=True)
    if stream.tell()>512000:
        raise ValueError("Export exceeds limit")
    return stream.getvalue()


def available(item):
    if not item.image or item.day < timezone.localdate()-timedelta(days=89):
        return False
    try:
        return (Path(settings.VERSE_STORAGE)/item.image).stat().st_size==item.size
    except OSError:
        return False


def prepare(item):
    if available(item):
        return False
    data = export(item)
    root = Path(settings.VERSE_STORAGE)
    root.mkdir(exist_ok=True,parents=True,mode=0o700)
    name = uuid4().hex+".jpg"
    path = root/name
    with path.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    with transaction.atomic():
        lock_calendar()
        row = VerseDay.objects.select_for_update().select_related("verse").filter(
            day=item.day,revision=item.revision).first()
        if not row or available(row) or row.verse.state!="approved":
            path.unlink(missing_ok=True)
            return False
        VerseDay.objects.filter(pk=row.pk).update(image=name,size=len(data))
    return True


def cleanup():
    root = Path(settings.VERSE_STORAGE)
    cutoff = timezone.localdate()-timedelta(days=89)
    with transaction.atomic():
        lock_calendar()
        expired = VerseDay.objects.exclude(image="").filter(day__lt=cutoff)
        for row in expired[:100]:
            VerseDay.objects.filter(pk=row.pk).update(image="",size=0)
        live = set(VerseDay.objects.filter(day__gte=cutoff).exclude(verse__state="revoked")
                   .exclude(verse__valid_until__lt=timezone.localdate()).values_list("image",flat=True))
    for file in root.glob("*.jpg"):
        if file.name not in live and file.stat().st_mtime < timezone.now().timestamp()-3600:
            if not VerseDay.objects.filter(image=file.name,day__gte=cutoff,verse__state__in=["approved","disabled"]
                ).exclude(verse__valid_until__lt=timezone.localdate()).exists():
                file.unlink(missing_ok=True)
