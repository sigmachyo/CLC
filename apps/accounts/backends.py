"""Sandbox backend; production never enables local authentication at this milestone."""
from django.conf import settings
from django.contrib.auth.backends import BaseBackend
from .models import Account
from .verification import password_account,take_login_budget

class SandboxEmailBackend(BaseBackend):
    def authenticate(self, request, username=None, password=None, email=None, **kwargs):
        if not self.enabled() or request is None:
            return None
        address=email if email is not None else username
        if not take_login_budget(address):
            return None
        account=password_account(address,password)
        if account and account.is_active:
            return account
        return None

    @staticmethod
    def enabled():
        return (settings.ENABLE_LOCAL_AUTH_SANDBOX and
                settings.EMAIL_BACKEND == "django.core.mail.backends.locmem.EmailBackend")

    def get_user(self,user_id):
        if not self.enabled():
            return None
        return Account.objects.filter(pk=user_id,is_active=True).first()
