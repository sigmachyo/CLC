"""Scoped changes to the draft image and immediate withdrawal of rights."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST, require_safe

from apps.accounts.editorial import editor
from apps.accounts.staff import protected, session_id
from apps.content.covers import Decision, Upload, serve, staged
from apps.content.models import EditorialImage, CoverAudit
from . import ministries, groups
from django import forms
from .models import Ministry, MinistryAudit, HomeGroup, GroupAudit


class GroupUpload(Upload):
    privacy = forms.BooleanField(label="Изображение необходимо. На нём нет участников, несовершеннолетних, частных семейных снимков, адресов и личных данных.")

    def clean_alt(self):
        value = self.cleaned_data["alt"]
        groups.public_text(value)
        return value


def change(key, pk, decision, upload, *, group=False):
    if not decision.is_valid():
        raise ValidationError("Проверьте выбранное действие.")
    data = decision.cleaned_data
    action = data["action"]
    revoke = action == "withdraw"
    model = HomeGroup if group else Ministry
    caps = [("groups." if group else "ministry.") + ("manage" if revoke else "edit")]
    if group and action=="add" and not isinstance(upload, GroupUpload):
        raise ValidationError("Проверьте разрешение на изображение группы.")
    editor(key, caps)
    with staged(action, upload) as image, transaction.atomic():
        session, _ = editor(key, caps, write=True)
        actor = session.staff.account.public_id
        item = model.objects.select_for_update().filter(
            pk=pk, generation=data["generation"]).exclude(status="withdrawn").first()
        if not item:
            raise ValidationError("Карточка изменилась. Обновите редактор.")
        if revoke:
            if not data["confirm"] or not data["target"]:
                raise ValidationError("Подтвердите отзыв прав.")
            affected = EditorialImage.objects.filter(pk__in=[item.cover_id, item.draft_cover_id],
                public_id=data["target"], withdrawn_at=None).update(withdrawn_at=timezone.now(), withdrawn_by=actor)
            if not affected:
                raise ValidationError("Обложка уже недоступна.")
        else:
            if not item.draft or (action == "remove" and not item.draft_cover_id):
                raise ValidationError("Сохраните черновик карточки.")
            if image:
                if not image.available:
                    raise ValidationError("Срок прав истёк во время загрузки.")
                image.creator = actor
                image.save(force_insert=True)
            previous = item.draft_cover.public_id if item.draft_cover_id else None
            item.draft_cover = image
        item.generation += 1
        item.save(update_fields=["draft_cover", "generation"])
        entry = dict(generation=item.generation,actor=actor,action="cover.revoke" if revoke else "cover." + action)
        if group:
            GroupAudit.objects.create(group=item,**entry)
        else:
            MinistryAudit.objects.create(ministry=item,**entry)
        CoverAudit.objects.create(actor=actor, generation=item.generation, action=action,
            image=data["target"] if revoke else image.public_id if image else previous,
            replaced=previous if image else None, **({"group":item} if group else {"ministry":item}))


@protected
@require_POST
def update(request, pk, group=False):
    upload = (GroupUpload if group else Upload)(request.POST, request.FILES)
    try:
        change(session_id(request), pk, Decision(request.POST), upload, group=group)
    except (ValidationError, OSError) as exc:
        return render(request,"cms/ministry_cover_error.html",dict(pk=pk,group=group,
            errors=exc.messages if isinstance(exc,ValidationError) else ["Хранилище недоступно."],
            form=upload if request.POST.get("action")=="add" else None),status=400)
    return redirect("cms_group" if group else "cms_ministry",pk=pk)


@require_safe
def public(request, pk, uid, group=False):
    visible = groups.visible if group else ministries.visible
    return serve(get_object_or_404(visible(), pk=pk, cover__public_id=uid).cover)


@protected
@require_safe
def preview(request, pk, uid, group=False):
    model = HomeGroup if group else Ministry
    editor(session_id(request), ["groups.edit","groups.manage"] if group else ["ministry.edit","ministry.manage"])
    item = get_object_or_404(model.objects.select_related("draft_cover").exclude(status="withdrawn"),
                             pk=pk, draft_cover__public_id=uid)
    if not item.draft:
        raise Http404
    return serve(item.draft_cover)
