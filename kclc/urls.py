from django.urls import path
from apps.core.views import health
from apps.content import views as content
from apps.events import views as events
urlpatterns = [
    path("",content.home,name="home"),
    path("about/",content.simple_page,{"code":"about"},name="about"),
    path("visit/",content.simple_page,{"code":"visit"},name="visit"),
    path("alpha/",content.simple_page,{"code":"alpha"},name="alpha"),
    path("announcements/<slug:slug>/",content.announcement_detail,name="announcement_detail"),
    path("events/",events.event_list,name="events"),
    path("events/<slug:slug>/",events.event_detail,name="event_detail"),
    path("calendar/",content.legacy_events),
    path("library/events/",content.legacy_events),
    path("healthz/",health),
]
# Excluded/deferred features, unverified login and staff routes are not registered.
