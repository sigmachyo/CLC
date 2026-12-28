from datetime import date, timedelta
from pathlib import Path

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import FileResponse, Http404
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from . import verses, verse_images
from .models import VerseDay, Verse


def parse(day):
    try:
        value = date.fromisoformat(day)
    except ValueError:
        raise Http404
    if day!=value.isoformat() or value>timezone.localdate():
        raise Http404
    return value


@require_GET
def daily(request, day=None):
    item = verses.published(parse(day) if day else timezone.localdate())
    return render(request,"verse.html",dict(item=item,image=item and verse_images.available(item)),
                  status=404 if day and not item else 200)


@require_GET
def download(request,day,revision):
    item = verses.published(parse(day))
    if not item or item.revision!=revision or not verse_images.available(item):
        raise Http404
    try:
        file = (Path(settings.VERSE_STORAGE)/item.image).open("rb")
    except OSError:
        raise Http404
    return FileResponse(file,content_type="image/jpeg",as_attachment=True,filename=f"kclc-{day}.jpg")


class Decision(forms.Form):
    action = forms.ChoiceField(choices=[(v,v) for v in ("approve","manual","disable","revoke")])
    pk = forms.IntegerField(min_value=1,max_value=2**63-1)
    version = forms.IntegerField(min_value=0,max_value=2**31-1)
    confirm = forms.BooleanField()
    day = forms.DateField(required=False)


@protected
@require_http_methods(["GET","POST"])
def dashboard(request):
    key = session_id(request)
    _, grants = editor(key, verses.CAPS)
    today = timezone.localdate()
    post = request.POST if request.method=="POST" else None
    saving = post is not None and post.get("action")=="save"
    form = verses.Citation(post if saving else None,initial={"valid_from":today})
    errors = []
    try:
        if saving and form.is_valid():
            verses.create(key,post)
            return redirect("cms_verses")
        if post is not None and not saving:
            decision = Decision(post)
            if not decision.is_valid():
                raise ValidationError("Проверьте поля и подтвердите действие.")
            d = decision.cleaned_data
            if d["action"]=="manual":
                if not d["day"]:
                    raise ValidationError("Не указана дата.")
                verses.manual(key,d["day"],d["pk"],d["version"],d["confirm"])
            else:
                verses.decide(key,d["pk"],d["version"],d["action"],d["confirm"])
            return redirect("cms_verses")
    except ValidationError as error:
        errors = error.messages
    schedule = {x.day:x for x in VerseDay.objects.select_related("verse").filter(
        day__range=(today,today+timedelta(days=verses.DAYS)))}
    window = []
    candidates = list(Verse.objects.filter(state="approved",valid_from__lte=today+timedelta(days=verses.DAYS))
                      .order_by("reference","pk")[:500])
    for offset in range(verses.DAYS+1):
        day = today+timedelta(days=offset)
        item = schedule.get(day)
        available = [v for v in candidates if v.valid_from<=day and (not v.valid_until or day<=v.valid_until)]
        window.append(dict(day=day,item=item,options=available, image=item and verse_images.available(item),
                           small=len({v.passage for v in available})<8))
    page = Paginator(Verse.objects.order_by("-pk"),20).get_page(request.GET.get("page"))
    return render(request,"cms/verses.html",dict(form=form,errors=errors,page=page,window=window,
        edit="content.edit" in grants,publish="content.publish" in grants),status=400 if post is not None else 200)
