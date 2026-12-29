"""Public presentation on loopback with an empty disposable SQLite database."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def load_public_examples():
    """Only invoked after migrate in the disposable presentation database."""
    from datetime import datetime, timezone
    from apps.church.models import Location, Ministry

    checked = datetime(2026, 12, 29, 20, tzinfo=timezone.utc)
    examples = [
        ("Молодежное служение", "Встречи молодых людей для общения и разговора о вере.",
         "По воскресеньям в 17:00 на улице Робеспьера, 29. Вход со двора, цокольный этаж."),
        ("Прославление", "Музыка и пение на богослужениях церкви.",
         "В начале служения музыканты и вокалисты приглашают весь зал вместе петь и молиться."),
        ("Медиа отдел", "Работа с видео и трансляциями церковных встреч.",
         "Команда записывает воскресные собрания, ведёт прямые эфиры и готовит видеоматериалы семинаров и конференций."),
        ("Альфа", "Знакомство с христианством и обсуждение вопросов о вере.",
         "Здесь можно говорить о жизни и о Боге, задавать вопросы и слушать, что думают другие."),
        ("Подростковое служение", "Воскресные встречи для подростков.",
         "В 11:00 в зале «Underground» на улице Бограда, 134. Вход с левого торца здания ДК."),
        ("Служение для вдов и людей старшего возраста", "Общение и поддержка старшего поколения.",
         "Здесь можно познакомиться с другими прихожанами и рассказать, какая помощь вам нужна."),
        ("Царский сад", "Встречи для детей в церкви.",
         "Перед первым посещением уточните у команды, какая группа подойдёт ребёнку."),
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
        ("Левый берег · конференц-зал отеля «Золотое сечение»", "Партизана Железняка, 38"),
        ("Правый берег · цокольный этаж", "Свердловская, 3а"),
        ("Молодёжное служение · вход со двора", "Робеспьера, 29"),
    ]
    Location.objects.bulk_create([
        Location(name=name, public_address="Красноярск, ул. " + street, approved=True,
                 catalog_visible=True, verified_at=checked) for name, street in locations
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
