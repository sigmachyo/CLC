from apps.content.public_notice import conference
from django.views.generic import TemplateView
from apps.accounts import support
from apps.core.system import status as system_status
from apps.billing.inbox import receive
from apps.billing import checkout_views
from apps.billing import views as billing
from apps.registration import desk_views
from apps.registration import views as registration
from apps.library import live_views
from apps.library import views as library
from apps.content import verse_views
from apps.core.search import search
from apps.church import card_covers
from apps.church import prayer
from apps.church import ministry_views
from apps.church import group_views
from apps.church import views as church
from apps.events import cms as event_cms
from apps.content import covers
from apps.content import notice_views
from apps.content import cms
from apps.accounts import keyring
from apps.accounts import backup_views
from apps.accounts import devices
from apps.accounts.audit import journal
from apps.accounts import staff
from django.urls import path
from apps.core.views import health,liveness
from apps.content import views as content
from apps.events import views as events
from apps.accounts import views as accounts
from apps.accounts import social_views

urlpatterns = [
    path("prayer/", prayer.wall, name="prayer_wall"),
    path("prayer/<int:pk>/withdraw/", prayer.withdraw, name="prayer_withdraw"),
    path("staff/prayer/", prayer.moderation, name="prayer_moderation"),
    path("sandbox/payments/signal/", receive, name="sandbox_signal"),
    path("checkout/<uuid:pk>/", checkout_views.select, name="checkout"),
    path("orders/<uuid:pk>/", checkout_views.order, name="order"),
    path("staff/payments/<uuid:uid>/check/<uuid:pk>/", billing.recheck, name="payment_recheck"),
    path("staff/payments/<uuid:uid>/export/", billing.export, name="payment_export"),
    path("staff/payments/<uuid:uid>/reconcile/", billing.reconcile, name="payment_reconcile"),
    path("staff/payments/", billing.payment_index, name="payment_index"),
    path("staff/payments/<uuid:uid>/", billing.payments, name="payments"),
    path("staff/pricing/<uuid:uid>/", billing.manage, name="pricing"),
    path("staff/pricing/<uuid:uid>/<slug:kind>/<int:pk>/", billing.manage, name="pricing_edit"),
    path("staff/desk/<uuid:uid>/new/", desk_views.register, name="desk_register"),
    path("staff/desk/<uuid:uid>/lookup/", desk_views.lookup, name="desk_lookup"),
    path("staff/desk/<uuid:uid>/print/<uuid:pk>/", desk_views.output, name="desk_print"),
    path("staff/desk/<uuid:uid>/print/<uuid:pk>/<uuid:ticket>.pdf", desk_views.output, name="desk_pdf"),
    path("tickets/", registration.find, name="guest_tickets"),
    path("tickets/find/", registration.find, name="guest_find"),
    path("tickets/find/<uuid:pk>/", registration.find, name="guest_recover"),
    path("tickets/<uuid:pk>/", registration.ticket, name="ticket"),
    path("tickets/<uuid:pk>/<int:version>.png", registration.file, {"kind":"png"}, name="ticket_qr"),
    path("tickets/<uuid:pk>/<int:version>.pdf", registration.file, {"kind":"pdf"}, name="ticket_pdf"),
    path("staff/desk/", registration.desks, name="desks"),
    path("manage/events/<uuid:uid>/desk/", registration.desk, name="desk"),
    path("staff/desk/<uuid:uid>/", registration.desk, name="legacy_desk"),
    path("staff/admission/<uuid:uid>/participants/", registration.roster, name="roster"),
    path("staff/admission/<uuid:uid>/", registration.manage, name="cms_admission"),
    path("join/<uuid:uid>/login/",accounts.signin,name="join_login"),
    path("join/<uuid:uid>/", registration.start, name="guest_start"),
    path("join/proof/<uuid:pk>/", registration.verify, name="guest_proof"),
    path("join/finish/<uuid:pk>/", registration.finish, name="guest_finish"),
    path("join/receipt/<uuid:pk>/", registration.receipt, name="guest_receipt"),
    path("live/", live_views.watch, name="live"),
    path("staff/live/", live_views.dashboard, name="cms_live"),
    path("library/", library.listing, name="library"),
    path("library/videos/", library.listing, name="library_videos"),
    path("library/worship/", library.listing, {"kind":"worship"}, name="library_worship"),
    path("worship/", library.listing, {"kind":"worship"}, name="legacy_worship"),
    path("library/item/<uuid:pk>/", library.detail, name="material"),
    path("staff/library/", library.dashboard, name="cms_library"),
    path("staff/library/channels/", library.channels, name="cms_channels"),
    path("staff/library/channels/<int:pk>/", library.channels, name="cms_channel"),
    path("staff/library/<uuid:pk>/", library.edit, name="cms_material"),
    path("verse/", verse_views.daily, name="verse"),
    path("verse/<str:day>/", verse_views.daily, name="verse_day"),
    path("verse/<str:day>/<int:revision>.jpg", verse_views.download, name="verse_image"),
    path("staff/verses/", verse_views.dashboard, name="cms_verses"),
    path("search/", search, name="search"),
    path("groups/<uuid:pk>/cover/<uuid:uid>/", card_covers.public, {"group": True}, name="group_image"),
    path("staff/groups/<uuid:pk>/cover/", card_covers.update, {"group": True}, name="group_cover_update"),
    path("staff/groups/<uuid:pk>/cover/<uuid:uid>/", card_covers.preview, {"group": True}, name="group_preview_image"),
    path("ministries/<uuid:pk>/cover/<uuid:uid>/", card_covers.public, name="ministry_image"),
    path("staff/ministries/<uuid:pk>/cover/", card_covers.update, name="ministry_cover_update"),
    path("staff/ministries/<uuid:pk>/cover/<uuid:uid>/", card_covers.preview, name="ministry_preview_image"),
    path("ministries/", ministry_views.listing, name="ministries"),
    path("ministries/<uuid:pk>/", ministry_views.listing, name="ministry"),
    path("staff/ministries/", ministry_views.dashboard, name="cms_ministries"),
    path("staff/ministries/<uuid:pk>/", ministry_views.edit, name="cms_ministry"),
    path("home-meet/", group_views.listing, name="groups"),
    path("groups/", content.legacy_public, {"target":"groups"}),
    path("groups/<uuid:pk>/", group_views.listing, name="group"),
    path("staff/groups/", group_views.dashboard, name="cms_groups"),
    path("staff/groups/<uuid:pk>/", group_views.edit, name="cms_group"),
    path("regional-churches/", church.regions, name="regions"),
    path("locations/", church.places, name="places"),
    path("map/", content.legacy_public, {"target":"places"}),
    path("cerkvi-v-drugix-gorodax/", content.legacy_public, {"target":"cities"}),
    path("o-cerkvi-xristianskoj-zhizni/", content.legacy_public, {"target":"about"}),
    path("ministries/alfa-kurs/", content.legacy_public, {"target":"alpha"}),
    path("event-kalendar/", content.legacy_events),
    path("staff/directory/", church.directory, name="cms_directory"),
    path("staff/directory/<slug:kind>/<uuid:pk>/", church.edit, name="cms_directory_item"),
    path("staff/events/item/<slug:slug>/series/", event_cms.series_edit, name="cms_series"),
    path("staff/events/item/<slug:slug>/meeting/<str:ref>/", event_cms.exception, name="cms_exception"),
    path("event-covers/<slug:slug>/<uuid:uid>.jpg", covers.public, {"event": True}, name="event_cover_public"),
    path("staff/events/item/<slug:slug>/cover/", covers.update, {"event": True}, name="event_cover_update"),
    path("staff/events/item/<slug:slug>/<int:number>/cover/", covers.preview, {"event": True}, name="event_cover_preview"),
    path("staff/events/", event_cms.listing, name="cms_events"),
    path("staff/events/new/", event_cms.edit, name="cms_event_new"),
    path("staff/events/item/<slug:slug>/", event_cms.edit, name="cms_event"),
    path("staff/events/item/<slug:slug>/<int:number>/", event_cms.preview, name="cms_event_preview"),
    path("covers/<slug:slug>/<uuid:uid>.jpg", covers.public, name="cover_public"),
    path("staff/notices/item/<slug:slug>/cover/", covers.update, name="cover_update"),
    path("staff/notices/item/<slug:slug>/<int:number>/cover/", covers.preview, name="cover_preview"),
    path("staff/notices/", notice_views.listing, name="cms_notices"),
    path("staff/notices/new/", notice_views.edit, name="cms_notice_new"),
    path("staff/notices/item/<slug:slug>/", notice_views.edit, name="cms_notice"),
    path("staff/notices/item/<slug:slug>/<int:number>/", notice_views.preview, name="cms_notice_preview"),
    path("staff/pages/", cms.index, name="cms_pages"),
    path("staff/pages/<slug:code>/", cms.page, name="cms_page"),
    path("staff/pages/<slug:code>/<int:version>/", cms.preview, name="cms_preview"),
    path("staff/keys/", keyring.listing, name="staff_keys"),
    path("staff/keys/start/", keyring.start, name="key_start"),
    path("staff/keys/confirm/", keyring.confirm, name="key_confirm"),
    path("staff/codes/", backup_views.codes, name="staff_codes"),
    path("staff/recover/", backup_views.recover, name="staff_recover"),
    path("staff/replace/", backup_views.replace, name="staff_replace"),
    path("staff/sessions/", devices.listing, name="staff_devices"),
    path("staff/sessions/review/", devices.review, name="device_review"),
    path("staff/sessions/confirm/", devices.confirm, name="device_confirm"),
    path("staff/audit/", journal, name="staff_audit"),
    path("manage/support/",support.dashboard,name="account_support"),
    path("manage/system/",system_status,name="system_status"),
    path("manage/", staff.home, name="workspace"),
    path("staff/", staff.home, name="staff_home"),
    path("staff/login/", staff.signin, name="staff_login"),
    path("staff/access/", staff.manage, name="staff_manage"),
    path("staff/access/confirm/", staff.grant_confirm, name="grant_confirm"),
    path("staff/passkey/", staff.passkey, name="staff_passkey"),
    path("staff/verify/", staff.verify, name="staff_verify"),
    path("staff/logout/", staff.signout, name="staff_logout"),
    path("",content.home,name="home"),
    path("about/",content.simple_page,{"code":"about"},name="about"),
    path("events/2027/mens-conference/", conference, name="conference"),
    path("privacy-policy/privacy/", TemplateView.as_view(template_name="legal/document.html",
         extra_context={"title": "Политика конфиденциальности", "document": "legal/privacy.html"}), name="privacy_text"),
    path("privacy-policy/personal/", TemplateView.as_view(template_name="legal/document.html",
         extra_context={"title": "Политика в отношении обработки персональных данных",
                        "document": "legal/personal.html"}), name="personal_text"),
    path("privacy-policy/", TemplateView.as_view(template_name="policies.html"), name="policies"),
    path("visit/",content.simple_page,{"code":"visit"},name="visit"),
    path("alpha/",content.simple_page,{"code":"alpha"},name="alpha"),
    path("announcements/<slug:slug>/",content.announcement_detail,name="announcement_detail"),
    path("events/",events.event_list,name="events"),
    path("events/<slug:slug>/",events.event_detail,name="event_detail"),
    path("calendar/",content.legacy_events),
    path("library/events/",content.legacy_events),
    path("healthz/",health),
    path("livez/",liveness),
    path("readyz/",health),
    path("account/contact/", social_views.contact, name="social_contact"),
    path("accounts/social/<slug:provider>/", social_views.start, name="social_start"),
    path("accounts/social/<slug:provider>/confirm/", social_views.approve, name="social_approve"),
    path("accounts/signup/",accounts.signup,name="account_signup"),
    path("accounts/verify/",accounts.verify,name="account_verify"),
    path("accounts/set-password/",accounts.set_password,name="account_set_password"),
    path("accounts/recover/", accounts.recover, name="recover"),
    path("accounts/reset/", accounts.reset, name="reset"),
    path("accounts/login/",accounts.signin,name="account_login"),
    path("accounts/logout/",accounts.signout,name="account_logout"),
    path("profile/bookings/",registration.my_bookings,name="my_bookings"),
    path("profile/bookings/<uuid:pk>/link/<uuid:challenge>/",registration.link_booking,name="link_booking"),
    path("account/",accounts.profile,name="account_profile"),
    path("profile/",accounts.profile,name="legacy_profile"),
    path("profile/delete/",accounts.delete_profile,name="account_delete"),
]
# Account routes fail closed unless local sandbox explicitly enabled. Staff is not mounted.
