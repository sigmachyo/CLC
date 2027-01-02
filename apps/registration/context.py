from django.conf import settings


def guest_navigation(request):
    name=request.resolver_match.url_name if request.resolver_match else None
    private=request.path.startswith(("/staff/","/manage/","/accounts/","/account/","/profile/","/join/","/tickets/","/orders/","/checkout/"))
    selected={"home":"home","events":"events","event_detail":"events","live":"live",
              "library":"library","material":"library","library_videos":"library",
              "library_worship":"library","legacy_worship":"library","prayer_wall":"prayer",
              **dict.fromkeys(("about","visit","ministries","groups","places","regions","alpha"),"church")}.get(name,"more")
    return {
        "conference_demo": getattr(settings, "CONFERENCE_DEMO", False),
        "guest_navigation": settings.ENABLE_REGISTRATION_SANDBOX and request.is_secure(),
        "account_nav": settings.ENABLE_LOCAL_AUTH_SANDBOX and request.is_secure(),
        "public_nav": bool(name) and not private,
        "nav_item": selected,
    }
