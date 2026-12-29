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
from apps.content.models import EditorialImage
from .ministries import visible
from .models import Ministry, MinistryAudit


def change(key, pk, decision, upload):
    if not decision.is_valid():
        raise ValidationError("Проверьте выбранное действие.")
    data = decision.cleaned_data
    action = data["action"]
    revoke = action == "withdraw"
    caps = ["ministry.manage" if revoke else "ministry.edit"]
    editor(key, caps)
    with staged(action, upload) as image, transaction.atomic():
        session, _ = editor(key, caps, write=True)
        actor = session.staff.account.public_id
        item = Ministry.objects.select_for_update().filter(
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
                raise ValidationError("Сохраните черновик служения.")
            if image:
                if not image.available:
                    raise ValidationError("Срок прав истёк во время загрузки.")
                image.creator = actor
                image.save(force_insert=True)
            item.draft_cover = image
        item.generation += 1
        item.save(update_fields=["draft_cover", "generation"])
        MinistryAudit.objects.create(ministry=item, generation=item.generation, actor=actor,
            action="cover.revoke" if revoke else "cover." + action)


@protected
@require_POST
def update(request, pk):
    upload = Upload(request.POST, request.FILES)
    try:
        change(session_id(request), pk, Decision(request.POST), upload)
    except (ValidationError, OSError) as exc:
        return render(request,"cms/ministry_cover_error.html",dict(pk=pk,
            errors=exc.messages if isinstance(exc,ValidationError) else ["Хранилище недоступно."],
            form=upload if request.POST.get("action")=="add" else None),status=400)
    return redirect("cms_ministry",pk=pk)


@require_safe
def public(request, pk, uid):
    return serve(get_object_or_404(visible(), pk=pk, cover__public_id=uid).cover)


@protected
@require_safe
def preview(request, pk, uid):
    editor(session_id(request), ["ministry.edit","ministry.manage"])
    item = get_object_or_404(Ministry.objects.select_related("draft_cover").exclude(status="withdrawn"),
                             pk=pk, draft_cover__public_id=uid)
    if not item.draft:
        raise Http404
    return serve(item.draft_cover)
