"""Public presentation on loopback with an empty disposable SQLite database."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def load_public_examples():
    """Only invoked after migrate in the disposable presentation database."""
    from datetime import datetime, timezone
    from apps.church.models import Ministry

    examples = [
        ("Молодежное служение", "Встречи молодых людей для общения и разговора о вере."),
        ("Прославление", "Музыка и пение на богослужениях церкви."),
        ("Медиа отдел", "Работа с видео и трансляциями церковных встреч."),
        ("Альфа", "Знакомство с христианством и обсуждение вопросов о вере."),
        ("Подростковое служение", "Встречи для подростков в церкви."),
        ("Служение для вдов и людей старшего возраста", "Общение и поддержка старшего поколения."),
    ]
    Ministry.objects.bulk_create([
        Ministry(title=title, summary=summary, status="published", participation="info",
                 verified_at=datetime(2026, 12, 29, 20, tzinfo=timezone.utc))
        for title, summary in examples
    ])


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
            load_public_examples()
            call_command("runserver", "127.0.0.1:8000", use_reloader=False)
        finally:
            connections.close_all()


if __name__ == "__main__":
    main()
