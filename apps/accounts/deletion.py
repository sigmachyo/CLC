"""Owner-only deletion of a sandbox profile. Booking ownership is independent."""
from django.contrib.auth.hashers import check_password
from django.db import transaction

from .mfa import audit
from .models import Account, StaffAccess, VerificationChallenge
from .verification import take_login_budget


def delete_owned_profile(owner, version, password):
    email = owner.emails.filter(verified_at__isnull=False).values_list("email", flat=True).first()
    if not email or not take_login_budget(email) or not check_password(password, owner.password):
        audit(owner, "profile.delete.denied")
        return "Не удалось подтвердить действие."
    with transaction.atomic():
        account = Account.objects.select_for_update().filter(
            pk=owner.pk, public_id=owner.public_id, is_active=True, auth_version=version,
        ).first()
        if (not account or account.password != owner.password or
                StaffAccess.objects.filter(account=account).exists()):
            audit(owner, "profile.delete.denied")
            return "Удаление сейчас недоступно."
        emails = list(account.emails.select_for_update().values_list("email", flat=True))
        if email not in emails or not account.emails.filter(email=email, verified_at__isnull=False).exists():
            audit(owner, "profile.delete.denied")
            return "Удаление сейчас недоступно."
        VerificationChallenge.objects.filter(email__in=emails).delete()
        audit(account, "profile.delete")
        account.delete()
    return None
