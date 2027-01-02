"""Local-only presentation with a persistent, isolated database."""
import os
from pathlib import Path
import argparse


def load_public_examples():
    """Only invoked after migrate in the disposable presentation database."""
    from datetime import datetime, timezone
    from apps.church.models import Location, Ministry

    checked = datetime(2026, 12, 29, 20, tzinfo=timezone.utc)
    examples = [
        ("Молодежное служение", "Встречи молодых людей для общения, молитвы и обсуждения веры.",
         "На встречах молодёжь знакомится, обсуждает веру и ищет возможности применить свои способности в служении. "
         "Время ближайшей встречи можно уточнить в календаре церкви."),
        ("Прославление", "Команда ведёт общинное пение на богослужениях и участвует в церковных конференциях.",
         "Вместе с церковью музыканты и вокалисты молятся и поют. Команда также работает над собственными музыкальными записями."),
        ("Медиа отдел", "Работа с видео и трансляциями церковных встреч.",
         "Команда записывает воскресные собрания, ведёт прямые эфиры и готовит видеоматериалы семинаров и конференций."),
        ("Альфа", "Знакомство с христианством и обсуждение вопросов о вере.",
         "Здесь можно говорить о жизни и о Боге, задавать вопросы и слушать, что думают другие."),
        ("Подростковое служение", "Воскресные встречи для подростков.",
         "В 11:00 в зале «Underground» на улице Бограда, 134. Вход с левого торца здания ДК."),
        ("Служение для вдов и людей старшего возраста", "Общение и поддержка старшего поколения.",
         "Здесь можно познакомиться с другими прихожанами и рассказать, какая помощь вам нужна."),
        ("Царский сад", "Детское служение с библейскими уроками, играми и творчеством.",
         "Занятия проходят в возрастных группах. Команда помогает детям знакомиться с Библией, общаться и участвовать в общих играх. "
         "Перед первым визитом уточните подходящую группу у офиса церкви."),
        ("Пророческое служение", "О даре пророчества и его месте в жизни церкви.",
         "Здесь можно поговорить о духовных дарах и о том, как применять их в служении другим людям."),
        ("Клуб друзей", "Знакомства и дружеское общение.",
         "Встречи для тех, кто хочет расширить круг общения и найти друзей в церкви."),
        ("Тюремное служение", "Духовная поддержка людей в местах лишения свободы.",
         "Участники служения рассказывают о Евангелии и поддерживают людей, отбывающих наказание."),
        ("Молитвенная гора", "Совместная молитва.",
         "Обратитесь в церковь, чтобы узнать, когда можно присоединиться к молитве."),
        ("Служение СОЗО", "Молитва и личные отношения с Богом.",
         "Чтобы узнать, как проходит встреча и как к ней подготовиться, свяжитесь с церковью."),
    ]
    Ministry.objects.bulk_create([
        Ministry(title=title, summary=summary, description=body, status="published",
                 participation="info", verified_at=checked)
        for title, summary, body in examples
    ])
    locations = [
        ("ДК «Комбайностроителей» · основной зал", "Бограда, 134"),
        ("Левобережный филиал", "8 Марта, 24Г"),
        ("Правый берег · цокольный этаж", "Свердловская, 3а"),
        ("Молодёжное служение · вход со двора", "Робеспьера, 29"),
    ]
    Location.objects.bulk_create([
        Location(name=name, public_address="Красноярск, ул. " + street, approved=True,
                 catalog_visible=True, verified_at=checked) for name, street in locations
    ])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init-only", action="store_true")
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--postgres", action="store_true", help="Local socket, kclc_showcase only")
    backend.add_argument("--mysql", action="store_true", help="Local loopback, kclc_showcase only")
    args = parser.parse_args()
    os.environ["DJANGO_SETTINGS_MODULE"] = "kclc.settings.development"
    for name in ("DB_ENGINE", "DB_NAME", "KCLC_AUTH_SANDBOX", "KCLC_REGISTRATION_SANDBOX",
                 "KCLC_FINANCE_SANDBOX", "DJANGO_SECRET_KEY"):
        os.environ.pop(name, None)
    import django
    from django.conf import settings
    from django.core.management import call_command

    directory = "demo"
    if args.postgres:
        if not os.environ.get("DB_HOST", "").startswith("/"):
            parser.error("Нужен локальный Unix-сокет PostgreSQL")
        os.environ["DB_NAME"] = "kclc_showcase"
        directory = "demo-pg"
    if args.mysql:
        if os.environ.get("DB_HOST") != "127.0.0.1":
            parser.error("Нужен локальный MySQL на 127.0.0.1")
        os.environ["DB_ENGINE"] = "mysql"
        os.environ["DB_NAME"] = "kclc_showcase"
        directory = "demo-mysql"
    root = Path(__file__).resolve().parent / "private" / directory
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    if directory == "demo":
        settings.DATABASES["default"]["NAME"] = root / "show.sqlite3"
    settings.EDITORIAL_STORAGE = root / "covers"
    settings.LOCAL_PRESENTATION = True
    django.setup()
    from django.db import connections, transaction
    from apps.content.showcase_import import import_showcase
    from apps.church.models import Ministry, Location
    from apps.library.models import Material, Source
    from apps.content.models import Announcement
    try:
        call_command("migrate", interactive=False, verbosity=0)
        with transaction.atomic():
            if not Ministry.objects.exists() and not Location.objects.exists():
                load_public_examples()
        import_showcase()
        print(f"Медиатека: {Material.objects.count()}, источники: {Source.objects.count()}, "
              f"анонсы: {Announcement.objects.count()}", flush=True)
        if not args.init_only:
            call_command("runserver", "127.0.0.1:8000", use_reloader=False)
    finally:
        connections.close_all()


if __name__ == "__main__":
    main()
