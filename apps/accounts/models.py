"""Persistence boundary only: public signup and signin are not exposed yet."""
import uuid
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
class Account(AbstractBaseUser):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    first_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    is_active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    USERNAME_FIELD = "public_id"
    objects = BaseUserManager()
class EmailIdentity(models.Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="emails")
    email = models.EmailField(max_length=254)
    verified_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(Lower("email"), name="accounts_email_case_unique")]
class SocialIdentity(models.Model):
    class Provider(models.TextChoices):
        YANDEX = "yandex", "Яндекс ID"
        VK = "vk", "VK ID"
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="social_identities")
    provider = models.CharField(max_length=12, choices=Provider.choices)
    subject = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider","subject"], name="accounts_social_unique"),
            models.CheckConstraint(condition=Q(provider__in=["yandex","vk"]), name="accounts_social_provider"),
        ]
