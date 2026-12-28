from django.conf import settings


def guest_navigation(request):
    return {"guest_navigation": settings.ENABLE_REGISTRATION_SANDBOX and request.is_secure()}
