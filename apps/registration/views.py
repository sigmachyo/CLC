from functools import wraps
from uuid import uuid4, UUID

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from apps.accounts.editorial import editor
from apps.core.otp import guidance
from apps.accounts.staff import protected, session_id
from apps.events.models import EventOccurrence
from . import services,recovery,account_checkout
from .models import Admission, GuestProof, Booking


def gated(view):
    @wraps(view)
    def wrapper(request,*args,**kwargs):
        if not settings.ENABLE_REGISTRATION_SANDBOX or not request.is_secure():
            raise Http404
        services.guard()
        return view(request,*args,**kwargs)
    return wrapper


def browser(request):
    if "guest_browser" not in request.session:
        request.session.cycle_key()
        request.session["guest_browser"]=str(uuid4())
    return UUID(request.session["guest_browser"])


class Conditions(forms.ModelForm):
    version=forms.IntegerField(widget=forms.HiddenInput,min_value=0,max_value=2**31-1)
    confirm=forms.BooleanField(label="Подтверждаю условия тестовой регистрации")

    class Meta:
        model=Admission
        fields=("enabled","named","capacity","per_booking","opens_at","closes_at","ticketed","checkin_start","checkin_end","on_site")
        labels=dict(on_site="Разрешить бесплатное оформление на стойке в окне входа",ticketed="Выдавать индивидуальные билеты",checkin_start="Начало допуска по билетам",
                    checkin_end="Окончание допуска по билетам",enabled="Открыть запись в указанный период",named="Именная запись",
                    capacity="Вместимость (пусто — без технического лимита)",per_booking="За одну операцию",
                    opens_at="Начало регистрации",closes_at="Конец регистрации")
        widgets={field:forms.DateTimeInput(format="%Y-%m-%dT%H:%M",attrs={"type":"datetime-local"})
                 for field in ("opens_at","closes_at","checkin_start","checkin_end")}


@protected
@gated
@require_http_methods(["GET","POST"])
def manage(request,uid):
    row=get_object_or_404(EventOccurrence.objects.select_related("event"),public_id=uid,event__registration_mode__in=["free","paid"] if settings.ENABLE_FINANCE_SANDBOX else ["free"])
    key=session_id(request)
    _,grants=editor(key,["registration.view","registration.manage","pricing.manage"],event_id=row.event_id)
    policy=Admission.objects.filter(occurrence=row).first()
    form=Conditions(request.POST if request.method=="POST" else None,instance=policy,
        initial={"version":policy.generation} if policy else dict(version=0,opens_at=timezone.now(),
            closes_at=row.effective_start_at))
    if form.is_valid():
        values=form.cleaned_data.copy()
        values.pop("confirm")
        try:
            services.configure(key,row,**values)
            return redirect("cms_admission",uid=uid)
        except ValidationError as error:
            form.add_error(None,error)
    return render(request,"registration/manage.html",dict(meeting=row,form=form,roster=policy and "registration.view" in grants,edit="registration.manage" in grants,
        pricing="pricing.manage" in grants and policy and row.event.registration_mode=="paid",
        count=services.active_count(policy) if policy else 0),status=400 if request.method=="POST" else 200)


class Start(forms.Form):
    def __init__(self, *args, limit=10, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["quantity"] = forms.IntegerField(
            label="Число участников", min_value=1, max_value=limit, initial=1,
            widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
        )

    email=forms.EmailField(label="Тестовая почта оформителя",max_length=254,
                           widget=forms.EmailInput(attrs={"placeholder":"guest@example.invalid"}))


class Code(forms.Form):
    code=forms.RegexField(regex=r"^[0-9]{8}$",max_length=8,label="Код из восьми цифр",widget=forms.TextInput(
        attrs={"inputmode":"numeric","autocomplete":"one-time-code"}))


def participant_defaults(request, proof):
    requested = request.method == "POST" and "use_profile" in request.POST
    if not requested and (request.method != "GET" or not proof.account_id):
        return None
    if not request.user.is_authenticated or "quote" in request.POST:
        raise Http404
    if not requested:
        return [{"first_name": request.user.first_name, "last_name": request.user.last_name}] + [
            {} for _ in range(proof.quantity - 1)
        ]
    rows=[{field:request.POST.get(f"person-{i}-{field}","") for field in ("first_name","last_name","rate")}
          for i in range(proof.quantity)]
    for field in ("first_name","last_name"):
        value=getattr(request.user,field)
        if value and not rows[0][field].strip():
            rows[0][field]=value
    return rows


class Person(forms.Form):
    first_name=forms.CharField(label="Имя",max_length=80)
    last_name=forms.CharField(label="Фамилия",max_length=80)


@sensitive_post_parameters()
@gated
@require_http_methods(["GET","POST"])
def start(request,uid):
    policy=get_object_or_404(Admission.objects.select_related("occurrence__event"),occurrence__public_id=uid,
        occurrence__event__status="published",occurrence__event__registration_mode__in=["free","paid"] if settings.ENABLE_FINANCE_SANDBOX else ["free"])
    paid=policy.occurrence.event.registration_mode=="paid"
    pending=None
    if paid and (request.user.is_authenticated or "guest_browser" in request.session):
        from apps.billing.checkout_views import accessible_orders
        pending=accessible_orders(request).filter(admission=policy,state__in=["pending","review"]).order_by(
            "-created_at","id").values_list("pk",flat=True).first()
    if not services.available(policy,paid=paid):
        return render(request,"registration/closed.html",dict(pending=pending),status=409)
    personal=request.method=="POST" and request.POST.get("checkout_mode")=="account"
    prefill=request.method=="POST" and "use_profile" in request.POST
    if prefill:
        if not request.user.is_authenticated:
            raise Http404
        address=request.user.emails.filter(verified_at__isnull=False).values_list("email",flat=True).first()
        form=Start(limit=policy.per_booking,initial={"email":address or "","quantity":request.POST.get("quantity","1")})
    else:
        form=Start(request.POST if request.method=="POST" else None,limit=policy.per_booking)
    if personal:
        form=Start({"quantity":request.POST.get("quantity")},limit=policy.per_booking)
        form.fields["email"].required=False
        if not request.user.is_authenticated:
            raise Http404
    if form.is_valid():
        try:
            if personal:
                proof=account_checkout.begin(policy,browser(request),request.user,form.cleaned_data["quantity"])
                return redirect("checkout" if paid else "guest_finish",pk=proof.pk)
            proof=services.request_code(policy,browser(request),**form.cleaned_data)
            if proof:
                return redirect("guest_proof",pk=proof)
            form.add_error(None,"Слишком много попыток. Повторите позже.")
        except ValidationError as error:
            form.add_error(None,error)
    return render(request,"registration/start.html",dict(form=form,policy=policy,paid=paid,pending=pending,member=request.user.is_authenticated and request.user.emails.filter(verified_at__isnull=False).exists()),
                  status=400 if form.errors else 200)


@sensitive_post_parameters()
@gated
@require_http_methods(["GET","POST"])
def verify(request,pk):
    client=browser(request)
    proof=get_object_or_404(GuestProof,pk=pk,owner_digest=services.owner(client),used_at=None)
    account_checkout.check_owner(proof,request.user)
    step="checkout" if proof.admission.occurrence.event.registration_mode=="paid" else "guest_finish"
    if proof.verified_at:
        return redirect(step,pk=pk)
    form=Code(request.POST if request.method=="POST" else None)
    if form.is_valid():
        if services.verify(pk,client,form.cleaned_data["code"]):
            return redirect(step,pk=pk)
        form.add_error(None,"Код не подошёл или истёк.")
    return render(request,"registration/verify.html",dict(form=form,proof=proof,paid=step=="checkout",delivery=guidance("registration.guestproof",pk)),status=400 if form.errors else 200)


@sensitive_post_parameters()
@gated
@require_http_methods(["GET","POST"])
def finish(request,pk):
    client=browser(request)
    proof=get_object_or_404(GuestProof.objects.select_related("admission__occurrence__event"),pk=pk,
        owner_digest=services.owner(client),verified_at__isnull=False,expires_at__gt=timezone.now())
    account_checkout.check_owner(proof,request.user)
    if proof.used_at:
        return redirect("guest_receipt",pk=get_object_or_404(Booking,operation=pk).pk)
    policy=proof.admission
    if proof.generation!=policy.generation or proof.occurrence_revision!=policy.occurrence.revision or not services.available(policy,proof.quantity):
        return render(request,"registration/closed.html",status=409)
    post=request.POST if request.method=="POST" else None
    initial=participant_defaults(request,proof)
    if initial is not None:
        post=None
    people=[Person(post,prefix=f"person-{i}",initial=initial[i] if initial else None)
        for i in range(proof.quantity)] if policy.named else []
    errors=[]
    if post is not None and all(person.is_valid() for person in people):
        try:
            rows=[person.cleaned_data for person in people] if people else [{} for _ in range(proof.quantity)]
            from .repeats import possible_duplicate
            if post.get("repeat") != "yes" and possible_duplicate(proof, rows, client, request.user):
                return render(request,"registration/finish.html",dict(
                    proof=proof, people=people, terms=services.TERMS, duplicate=True,
                    member=request.user.is_authenticated))
            booking=services.complete(pk,client,rows,consent=post.get("consent"),account=request.user)
            return redirect("guest_receipt",pk=booking.pk)
        except ValidationError as error:
            errors=error.messages
    return render(request,"registration/finish.html",dict(proof=proof,people=people,terms=services.TERMS,errors=errors,member=request.user.is_authenticated),
                  status=400 if post is not None else 200)


@gated
@require_http_methods(["GET","POST"])
def receipt(request,pk):
    client=browser(request)
    booking=get_object_or_404(recovery.owned(client,request.user).select_related("admission__occurrence__event").prefetch_related("participants__ticket"),
        pk=pk)
    renewed=booking.bookingaccess_set.filter(recovery__owner_digest=services.owner(client),
        recovery__verified_at__isnull=False).order_by("-recovery__expires_at").values_list("recovery__expires_at",flat=True).first()
    if renewed and (booking.owner_digest!=services.owner(client) or renewed>booking.access_until):
        booking.access_until=renewed
    errors=[]
    if request.method=="POST":
        try:
            if not request.POST.get("confirm"):
                raise ValidationError("Подтвердите отмену.")
            services.cancel(pk,UUID(request.POST.get("participant","")),client,request.user)
            return redirect("guest_receipt",pk=pk)
        except ValueError:
            raise Http404
        except ValidationError as error:
            errors=error.messages
    return render(request,"registration/receipt.html",dict(booking=booking,errors=errors,linked=request.user.is_authenticated and Booking.objects.filter(recovery.account_scope(request.user),pk=pk).exists()),
                  status=400 if errors else 200)


@gated
@require_http_methods(["GET","POST"])
def ticket(request,pk):
    from . import tickets
    client=browser(request)
    item=get_object_or_404(tickets.authorized(client,request.user),pk=pk)
    errors=[]
    if request.method=="POST":
        try:
            raw=request.POST.get("version","")
            if not request.POST.get("confirm") or not raw.isdigit() or not raw.isascii() or len(raw)>10:
                raise ValidationError("Подтвердите замену QR.")
            tickets.rotate(pk,client,int(raw),request.user)
            return redirect("ticket",pk=pk)
        except ValidationError as error:
            errors=error.messages
    return render(request,"registration/ticket.html",dict(ticket=item,meeting=item.participant.booking.admission.occurrence,
        active=tickets.usable(item),errors=errors),status=400 if errors else 200)


@gated
@require_http_methods(["GET"])
def file(request,pk,version,kind):
    from django.http import HttpResponse
    from . import tickets,printing
    if version>2**31-1:
        raise Http404
    item=get_object_or_404(tickets.authorized(browser(request),request.user),pk=pk,generation=version)
    if not tickets.usable(item):
        raise Http404
    try:
        if kind=="pdf":
            response=HttpResponse(printing.pdf(item),content_type="application/pdf")
            response["Content-Disposition"]=f'attachment; filename="kclc-{item.number}.pdf"'
            return response
        return HttpResponse(tickets.qr(item),content_type="image/png")
    except (ValidationError,OSError):
        raise Http404


SCAN_RESULTS={"entered":"Вход отмечен","used":"Вход уже отмечен","closed":"Вход закрыт",
              "invalid":"Код не найден или заменён","other":"Билет на другую встречу","revoked":"Билет отозван"}


@protected
@gated
@require_http_methods(["GET"])
def desks(request):
    from apps.accounts.policy import valid_session
    from apps.accounts.mfa import current_grants
    from django.core.exceptions import PermissionDenied
    session=valid_session(session_id(request),timezone.now())
    if not session:
        raise PermissionDenied
    from .desk import CAPS
    allowed=current_grants(session.staff,timezone.now()).filter(capability__in=CAPS,scope_type="occurrence")
    rows=EventOccurrence.objects.filter(pk__in=allowed.values("occurrence_id"),admission__ticketed=True,
        admission__checkin_end__gt=timezone.now()).select_related("event").order_by("effective_start_at")[:50]
    return render(request,"registration/desks.html",dict(rows=rows))


@sensitive_post_parameters()
@protected
@gated
@require_http_methods(["GET","POST"])
def desk(request,uid):
    from . import tickets
    key=session_id(request)
    row=get_object_or_404(EventOccurrence.objects.select_related("event"),public_id=uid,admission__ticketed=True)
    from .desk import CAPS
    _,grants=editor(key,CAPS,event_id=row.event_id,occurrence_id=row.pk)
    status=item=None
    if request.method=="POST":
        status,item=tickets.scan(key,row,request.POST.get("code","").strip())
    return render(request,"registration/desk.html",dict(meeting=row,result=SCAN_RESULTS.get(status),
        success=status=="entered",ticket=item,scan="checkin.scan" in grants,
        lookup="checkin.lookup" in grants,onsite="desk.register" in grants and row.admission.on_site))


class Find(forms.Form):
    email=forms.EmailField(label="Тестовая почта оформителя",max_length=254)
    operation=forms.UUIDField(label="Номер заказа или операции, если сохранился",required=False)


@sensitive_post_parameters()
@gated
@require_http_methods(["GET","POST"])
def find(request,pk=None):
    client=browser(request)
    post=request.POST if request.method=="POST" else None
    if not pk:
        form=Find(post)
        if form.is_valid():
            try:
                challenge=recovery.start(client,**form.cleaned_data)
                if challenge:
                    return redirect("guest_recover",pk=challenge)
                form.add_error(None,"Слишком много попыток. Повторите позже.")
            except ValidationError as error:
                form.add_error(None,error)
        return render(request,"registration/find.html",dict(form=form),status=400 if form.errors else 200)
    item=get_object_or_404(recovery.Recovery,pk=pk,owner_digest=services.owner(client),
                           expires_at__gt=timezone.now())
    if item.verified_at:
        if post is not None:
            return redirect("guest_recover",pk=pk)
        rows=Booking.objects.filter(bookingaccess__recovery=item).select_related(
            "admission__occurrence__event").order_by("-created_at")
        if request.user.is_authenticated:
            from django.db.models import Exists, OuterRef
            linked=Booking.objects.filter(recovery.account_scope(request.user),pk=OuterRef("pk"))
            rows=rows.annotate(saved=Exists(linked))
        orders=[]
        if settings.ENABLE_FINANCE_SANDBOX:
            from apps.billing.models import Order
            orders=list(Order.objects.filter(orderaccess__recovery=item,booking=None)
                .select_related("admission__occurrence__event").order_by("-created_at"))
        return render(request,"registration/find.html",dict(verified=True,rows=rows,orders=orders,proof=item,can_link=request.user.is_authenticated))
    form=Code(post)
    if form.is_valid():
        if recovery.verify(pk,client,form.cleaned_data["code"]):
            return redirect("guest_recover",pk=pk)
        form.add_error(None,"Код не подошёл или истёк.")
    return render(request,"registration/find.html",dict(form=form,challenge=True,delivery=guidance("registration.recovery",pk)),status=400 if form.errors else 200)


@gated
@require_http_methods(["POST"])
def link_booking(request,pk,challenge):
    if request.POST.get("confirm")!="yes":
        raise Http404
    recovery.link(request.user,browser(request),pk,challenge)
    return redirect("my_bookings")


@gated
@require_http_methods(["GET"])
def my_bookings(request):
    from django.core.paginator import Paginator
    if not request.user.is_authenticated:
        return redirect("account_login")
    scope=recovery.account_scope(request.user)
    orders=None
    if settings.ENABLE_FINANCE_SANDBOX:
        from apps.billing.models import Order
        pending=Order.objects.filter(account=request.user,booking=None).select_related(
            "admission__occurrence__event").order_by("-created_at","id")
        orders=Paginator(pending,10).get_page(request.GET.get("orders"))
    rows=Booking.objects.filter(scope).select_related(
        "admission__occurrence__event","purchase").order_by("-created_at","pk")
    return render(request,"registration/history.html",dict(page=Paginator(rows,20).get_page(request.GET.get("page")),
        orders=orders,finance=settings.ENABLE_FINANCE_SANDBOX))


@protected
@gated
@require_http_methods(["GET"])
def roster(request, uid):
    row = get_object_or_404(EventOccurrence, public_id=uid, admission__isnull=False)
    meeting, participants = services.roster(session_id(request), row, request.GET.get("page"))
    response = render(request, "registration/roster.html", {"meeting": meeting, "people": participants})
    response["Cache-Control"] = "private, no-store"
    return response
