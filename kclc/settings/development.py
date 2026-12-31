"""Local only. SQLite is for developer smoke tests; production cannot use it."""
from .base import *
import secrets
DEBUG = True
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or secrets.token_urlsafe(48)
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]", "testserver"]
if os.getenv("DB_ENGINE") == "mysql":
    from django.core.exceptions import ImproperlyConfigured

    required = ("DB_NAME", "DB_USER", "DB_PASSWORD", "DB_HOST")
    if any(not os.environ.get(key) for key in required):
        raise ImproperlyConfigured("MySQL connection settings required")
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": os.environ["DB_NAME"],
        "USER": os.environ["DB_USER"],
        "PASSWORD": os.environ["DB_PASSWORD"],
        "HOST": os.environ["DB_HOST"],
        "PORT": os.environ.get("DB_PORT", "3306"),
        "OPTIONS": {"charset": "utf8mb4", "connect_timeout": 5},
    }}
else:
    DATABASES = {"default": postgres_config() if os.getenv("DB_NAME") else {
        "ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "local.sqlite3",
    }}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
REGION_WEBSITE_HOSTS = ("clcnakhodka.ru", "kclc123.ru")

if os.name == "nt":
    VERSE_FONT_DIR = Path(os.environ["WINDIR"]) / "Fonts"
    VERSE_SANS_FONT_NAME = "arial.ttf"
    VERSE_SERIF_FONT_NAME = "times.ttf"

ENABLE_LOCAL_AUTH_SANDBOX = os.getenv("KCLC_AUTH_SANDBOX") == "1"
VERIFICATION_HMAC_KEY = os.getenv("VERIFICATION_HMAC_KEY") or secrets.token_urlsafe(48)

# Ephemeral, separate encryption key for isolated MFA tests only.
from cryptography.fernet import Fernet
STAFF_FACTOR_KEY = Fernet.generate_key()
STAFF_RP_ID = "localhost"
STAFF_ORIGIN = "https://localhost"
ENABLE_REGISTRATION_SANDBOX = ENABLE_LOCAL_AUTH_SANDBOX and os.getenv("KCLC_REGISTRATION_SANDBOX") == "1"
TICKET_KEY = Fernet.generate_key()
ENABLE_FINANCE_SANDBOX = ENABLE_REGISTRATION_SANDBOX and os.getenv("KCLC_FINANCE_SANDBOX") == "1"
SANDBOX_SIGNAL_TOKEN = os.getenv("KCLC_SANDBOX_SIGNAL_TOKEN", "") if ENABLE_FINANCE_SANDBOX else ""
