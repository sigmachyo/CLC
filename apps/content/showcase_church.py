"""Editorial snapshot of public church information for the local showcase."""
from datetime import datetime
from uuid import uuid5

from apps.church.models import ContactPoint, DirectoryAudit, DirectoryEntry, GroupAudit, GroupTerm, HomeGroup, Location, RegionalChurch
from apps.events import editorial as event_editorial
from apps.events.models import Event, EventCategory, EventRevision

from . import editorial
from .models import Page, PageBlock, PageRevision


PAGES = {
    "visit": (
        "Впервые у нас?",
        "Приходите на открытое богослужение. Адрес и время конкретной встречи есть в календаре церкви.",
        (
            ("text", "Как проходит богослужение",
             "Мы собираемся для общей молитвы, прославления и проповеди. "
             "Если не знаете, куда подойти, уточните вход у офиса церкви перед поездкой."),
            ("faq", "Где посмотреть программу и адрес?",
             "Откройте карточку встречи в календаре. В ней указаны площадка, время и условия участия."),
        ),
    ),
    "about": (
        "О церкви",
        "Церковь «Христианской Жизни» появилась в Красноярске в 1995 году. "
        "Первым старшим пастором стал Владимир Ашаев.",
        (
            ("text", "Во что мы верим",
             "В центре нашей жизни — отношения с Богом, молитва и изучение Библии. "
             "Мы верим в спасение через Иисуса Христа и хотим, чтобы Евангелие было видно в наших отношениях и поступках."),
            ("text", "Как живёт церковь",
             "Мы собираемся на воскресные богослужения, встречаемся в домашних группах, "
             "проводим курсы и конференции. Служения дают возможность поддерживать друг друга "
             "и участвовать в жизни церкви."),
            ("text", "Что для нас важно",
             "Мы стараемся строить открытые и доверительные отношения, поддерживать семьи и относиться "
             "с уважением к каждому человеку независимо от возраста, статуса и отношения к вере."),
            ("visit", "Спланировать первый визит", ""),
        ),
    ),
    "alpha": (
        "Альфа-курс",
        "Альфа — бесплатный курс для тех, кто хочет разобраться в основах христианской веры "
        "и обсудить вопросы о жизни в небольшой группе.",
        (
            ("text", "Как проходит встреча",
             "Обычно участники начинают с ужина, затем слушают короткое выступление и обсуждают тему встречи. "
             "Можно делиться своим мнением, задавать вопросы или просто слушать."),
            ("faq", "Для кого подходит курс?",
             "Для тех, кто впервые интересуется христианством, возвращается к вопросам веры "
             "или хочет обсудить их с другими. Опыт посещения церкви не требуется."),
            ("faq", "Сколько длится курс?",
             "Программа рассчитана на одиннадцать недель. В середине курса обычно предусмотрен выезд на выходные. "
             "Расписание и формат конкретного набора уточняют организаторы."),
        ),
    ),
}


HOME_GROUPS = {
    "Железнодорожный": "Смешанные и молодёжные встречи.",
    "Ленинский": "Мужская домашняя группа.",
    "Октябрьский": "Смешанная и молодёжная группы.",
    "Свердловский": "Женская и молодёжные группы.",
    "Советский": "Женские, смешанные и молодёжные встречи.",
    "Центральный": "Смешанная и мужская молодёжная группы.",
}


def import_home_groups(actor, checked):
    office = ContactPoint.objects.filter(
        kind="email", value="office@kclc.ru", approved=True, verified_at__isnull=False, withdrawn_at=None,
    ).first()
    if not office:
        return
    for name, summary in HOME_GROUPS.items():
        district, _ = GroupTerm.objects.get_or_create(
            kind="district", name=name, defaults={"created_by": actor},
        )
        key = uuid5(actor, "group-district:" + name)
        if HomeGroup.objects.filter(pk=key).exists() or HomeGroup.objects.filter(district=district).exists():
            continue
        group = HomeGroup.objects.create(
            pk=key, district=district, title=f"Домашние встречи · {name} район",
            summary=f"{summary} Напишите в офис церкви, чтобы уточнить возможность участия.",
            fallback=office, availability="check", status="published", verified_at=checked, generation=1,
        )
        GroupAudit.objects.create(group=group, actor=actor, generation=1, action="publish")

# Dated entries from the public calendar. No recurrence is inferred.
CALENDAR = (
    ("club-2027-01-02", "Клуб друзей", "Встреча для знакомства и общения.",
     "2027-01-02T12:00", "2027-01-02T15:00",
     "Библейский кабинет", "Красноярск, ул. Бограда, 134"),
    ("teens-2027-01-03", "Подростковое служение", "Встреча для подростков в зале Underground.",
     "2027-01-03T11:00", "2027-01-03T13:00",
     "Зал Underground", "Красноярск, ул. Бограда, 134"),
    ("youth-2027-01-03", "Молодёжная встреча · 22 года и старше", "Встреча молодёжного служения для группы 22+.",
     "2027-01-03T17:00", "2027-01-03T19:00",
     "Молодёжное служение · вход со двора", "Красноярск, ул. Робеспьера, 29"),
    ("teens-2027-01-10", "Подростковое служение", "Встреча для подростков в зале Underground.",
     "2027-01-10T11:00", "2027-01-10T13:00",
     "Зал Underground", "Красноярск, ул. Бограда, 134"),
)


def import_church(actor, checked):
    # Correct the original demo row only if an editor has not adopted or changed it.
    Location.objects.filter(
        name="Левый берег · конференц-зал отеля «Золотое сечение»",
        public_address="Красноярск, ул. Партизана Железняка, 38",
        verified_at=checked, directoryentry=None,
    ).update(name="Левобережный филиал", public_address="Красноярск, ул. 8 Марта, 24Г")

    for location in Location.objects.filter(
        catalog_visible=True, approved=True, verified_at=checked, directoryentry=None,
        name__in=("ДК «Комбайностроителей» · основной зал", "Левобережный филиал",
                  "Правый берег · цокольный этаж", "Молодёжное служение · вход со двора"),
    ):
        entry = DirectoryEntry.objects.create(location=location, generation=1)
        DirectoryAudit.objects.create(entry=entry, actor=actor, generation=1, action="publish")

    for code, (title, body, content) in PAGES.items():
        page, created = Page.objects.get_or_create(code=code)
        if not created:
            continue
        blocks = [dict(position=i, kind=kind, heading=heading, text=text, hidden=False)
                  for i, (kind, heading, text) in enumerate(content, 1)]
        data = dict(title=title, body=body, blocks=blocks)
        editorial.validate(code, data, publishing=True)
        revision = PageRevision.objects.create(page=page, version_number=1, title=title, body=body,
                                               author=actor, checksum=editorial.checksum(data))
        PageBlock.objects.bulk_create([PageBlock(revision=revision, **block) for block in blocks])
        editorial.publish(page, revision, checked)
        editorial.record(page, revision, actor, "publish", "public_snapshot")

    for position, (kind, label, value) in enumerate((
        ("phone", "Телефон офиса", "+73912811100"),
        ("email", "Почта церкви", "office@kclc.ru"),
    ), 1):
        key = uuid5(actor, "contact:" + kind)
        if DirectoryEntry.objects.filter(pk=key).exists() or ContactPoint.objects.filter(kind=kind, value=value).exists():
            continue
        contact = ContactPoint(kind=kind, label=label, value=value, position=position,
                               approved=True, verified_at=checked)
        contact.full_clean()
        contact.save()
        entry = DirectoryEntry.objects.create(pk=key, contact=contact, generation=1)
        DirectoryAudit.objects.create(entry=entry, actor=actor, generation=1, action="publish")

    import_home_groups(actor, checked)

    for city, website in (("Находка", "https://clcnakhodka.ru/"),
                          ("Новороссийск", "https://kclc123.ru/")):
        key = uuid5(actor, "region:" + city)
        if DirectoryEntry.objects.filter(pk=key).exists() or RegionalChurch.objects.filter(city=city).exists():
            continue
        region = RegionalChurch.objects.create(city=city, name="Церковь «Христианская жизнь»",
            website=website, approved=True, verified_at=checked)
        entry = DirectoryEntry.objects.create(pk=key, region=region, generation=1)
        DirectoryAudit.objects.create(entry=entry, actor=actor, generation=1, action="publish")

    category, _ = EventCategory.objects.get_or_create(code="church-meetings", defaults={"label": "Встречи"})
    import_main_service(actor, checked)
    for slug, title, description, start, end, room, address in CALENDAR:
        event, created = Event.objects.get_or_create(slug=slug, defaults={"title": title})
        if not created:
            continue
        place = Location.objects.filter(name=room, public_address=address).order_by("pk").first()
        if place is None:
            place = Location.objects.create(name=room, public_address=address, approved=True, verified_at=checked)
        revision = EventRevision.objects.create(
            event=event, number=1, author=actor, title=title, description=description, category=category,
            default_location=place, show_on_home=True, starts_at=datetime.fromisoformat(start + "+07:00"),
            ends_at=datetime.fromisoformat(end + "+07:00"),
        )
        event_editorial.apply_revision(event, revision, checked)
        event_editorial.record(event, actor, "publish", revision.number)


def import_main_service(actor, checked):
    """Regular main service from the public calendar on new.kclc.ru."""
    room = Location.objects.filter(name="ДК «Комбайностроителей» · основной зал",
                                   approved=True, withdrawn_at=None, verified_at__isnull=False).first()
    if not room or Event.objects.filter(is_main_service=True).exists():
        return
    event, created = Event.objects.get_or_create(slug="voskresnoe-bogosluzhenie")
    if not created:
        return
    category, _ = EventCategory.objects.get_or_create(code="worship", defaults={"label": "Богослужения"})
    revision = EventRevision.objects.create(event=event, number=1, author=actor,
        title="Воскресное богослужение", description="Общая молитва, прославление и проповедь.",
        category=category, default_location=room, is_main_service=True, interval_weeks=1,
        starts_at=datetime.fromisoformat("2027-01-03T11:00+07:00"),
        ends_at=datetime.fromisoformat("2027-01-03T13:00+07:00"))
    event_editorial.apply_revision(event, revision, checked)
    event_editorial.record(event, actor, "publish", revision.number)
