import os
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parents[2]
DEBUG = False
INSTALLED_APPS = [
    "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.staticfiles",
    "apps.core", "apps.accounts", "apps.church", "apps.events", "apps.content", "apps.library", "apps.registration", "apps.billing",
]
MIDDLEWARE = [
    "apps.core.diagnostics.Correlation",
    "django.middleware.security.SecurityMiddleware",
    "apps.core.middleware.SecurityBoundaryMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "apps.core.middleware.CoverRequestLimit",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.accounts.middleware.SandboxSessionBoundary",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "kclc.urls"
WSGI_APPLICATION = "kclc.wsgi.application"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "apps.church.directory.public_directory",
        "apps.registration.context.guest_navigation",
        "django.contrib.auth.context_processors.auth",
    ]},
}]
AUTH_USER_MODEL = "accounts.Account"
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
# Sandbox routes return 404 unless explicitly enabled in development.
ENABLE_LOCAL_AUTH_SANDBOX = False
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.SandboxEmailBackend"]
SESSION_COOKIE_AGE = 86400
SESSION_SAVE_EVERY_REQUEST = False
LOGIN_URL = "/accounts/login/"
VERIFICATION_HMAC_KEY = ""
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS":{"min_length":15}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "ru"
TIME_ZONE = "Asia/Krasnoyarsk"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_NAME = "kclc_session"
CSRF_COOKIE_NAME = "kclc_csrf"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
DATA_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 100
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
def postgres_config():
    from django.core.exceptions import ImproperlyConfigured
    required = ("DB_NAME", "DB_USER", "DB_PASSWORD", "DB_HOST")
    if any(not os.environ.get(key) for key in required):
        raise ImproperlyConfigured("PostgreSQL connection settings required")
    return {"ENGINE": "django.db.backends.postgresql", "NAME": os.environ["DB_NAME"],
            "USER": os.environ["DB_USER"], "PASSWORD": os.environ["DB_PASSWORD"],
            "HOST": os.environ["DB_HOST"], "PORT": os.environ.get("DB_PORT", "5432"),
            "CONN_MAX_AGE": 0, "CONN_HEALTH_CHECKS": True,
            "OPTIONS": {"connect_timeout": 5}}

# Preliminary D21.3 intervals. External website hosts require explicit approval.
LOCATION_REVIEW_DAYS = 180
REGION_REVIEW_DAYS = 90
DIRECTORY_GRACE_DAYS = 14
REGION_WEBSITE_HOSTS = ()
GROUP_REVIEW_DAYS = 60
GROUP_GRACE_DAYS = 14
MINISTRY_REVIEW_DAYS = 90
MINISTRY_GRACE_DAYS = 14
VERSE_STORAGE = BASE_DIR / "private" / "verse"
VERSE_FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
VERSE_SANS_FONT_NAME = "DejaVuSans.ttf"
VERSE_SERIF_FONT_NAME = "DejaVuSerif.ttf"
ENABLE_REGISTRATION_SANDBOX = False
ENABLE_FINANCE_SANDBOX = False
SANDBOX_SIGNAL_TOKEN = ""

# No default Django email/error handlers or request strings in the technical sink.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"diagnostic": {"()": "apps.core.diagnostics.DiagnosticFormatter"}},
    "handlers": {"diagnostic": {
        "class": "logging.StreamHandler", "level": "WARNING", "formatter": "diagnostic",
    }},
    "loggers": {
        name: {"handlers": ["diagnostic"], "level": "WARNING", "propagate": False}
        for name in ("django", "django.server", "django.request", "django.security", "django.db")
    },
}
EDITORIAL_STORAGE = BASE_DIR / "private" / "editorial"
EDITORIAL_QUOTA_BYTES = 256 * 1024 * 1024
