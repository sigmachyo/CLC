"""Local only. SQLite is for developer smoke tests; production cannot use it."""
from .base import *
import secrets
DEBUG = True
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or secrets.token_urlsafe(48)
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]", "testserver"]
DATABASES = {"default": postgres_config() if os.getenv("DB_NAME") else {
    "ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "local.sqlite3",
}}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
