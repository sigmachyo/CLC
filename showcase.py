"""Public presentation on loopback with an empty disposable SQLite database."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "kclc.settings.development"
    for name in ("DB_NAME", "KCLC_AUTH_SANDBOX", "KCLC_REGISTRATION_SANDBOX",
                 "KCLC_FINANCE_SANDBOX", "DJANGO_SECRET_KEY"):
        os.environ.pop(name, None)
    import django
    from django.conf import settings
    from django.core.management import call_command

    with TemporaryDirectory() as root:
        settings.DATABASES["default"]["NAME"] = Path(root) / "show.sqlite3"
        django.setup()
        from django.db import connections
        try:
            call_command("migrate", interactive=False, verbosity=0)
            call_command("runserver", "127.0.0.1:8000", use_reloader=False)
        finally:
            connections.close_all()


if __name__ == "__main__":
    main()
