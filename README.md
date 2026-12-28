# kclc — разработка по ТЗ 1.0-RC3

Рабочий старт нового релиза на существующем стеке Django. Это **не готовый production**, не замена живого сайта и не полный MVP. Первые вертикальные части R1/R2. Все согласованные модули остаются в целевом объёме. Исходный архив не изменён.

## Локальный запуск (чистая тестовая БД)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py test
python manage.py runserver 127.0.0.1:8000
```

Windows: активируйте .venv через .venv\Scripts\activate. Адрес http://127.0.0.1:8000/. Пустой старт намеренный: не выдумываем адреса, людей, даты или контакты. Служебный /healthz/ проверяет подключение к БД. Настройки development поддерживают локальную SQLite для быстрых функциональных тестов, либо PostgreSQL через DB_*; полноценная проверка блокировок и индексов обязательна на PostgreSQL. В production SQLite исключена.

## Документация

- docs/kclc_Master_Specification.md — единый источник требований.
- docs/kclc_Review_and_Open_Questions.md — обзор.
- docs/implementation-status.md — реальное покрытие/блокеры и следующий шаг.
- docs/source-provenance.md — происхождение и ограничения исходной миграции.
- AGENTS.md — постоянные инструкции для дальнейшей реализации в Codex.

В production-модуле конфигурации требуется независимо созданный секрет, явный список хостов, PostgreSQL и TLS; это не утверждённая конфигурация Timeweb. Не запускайте на production. Настоящие email, OAuth, оплаты, регистрация, права Staff и CMS ещё не активированы.
