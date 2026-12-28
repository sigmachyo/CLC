from django.contrib.auth import logout
from django.utils import timezone
from django.conf import settings

class SandboxSessionBoundary:
    """Server-side session invalidation by auth_version and hard expiry."""
    def __init__(self,get_response):
        self.get_response=get_response

    def __call__(self,request):
        if request.user.is_authenticated:
            now=int(timezone.now().timestamp())
            started=request.session.get("kclc_issued_at")
            version=request.session.get("kclc_auth_version")
            if (not settings.ENABLE_LOCAL_AUTH_SANDBOX or not isinstance(started,int)
                or started>now or now-started>=86400 or version!=request.user.auth_version
                or not request.user.is_active):
                logout(request)
        return self.get_response(request)
