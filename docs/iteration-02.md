# Итерация 02, 28.12.2026
Запущена по ручному запросу пользователя без ожидания расписания. Это не production-релиз.

## Проверенное
- PostgreSQL 16.2 запущен через временный тестовый пакет PG из PyPI pgserver 0.1.4, только в локальном процессе с отдельной изолированной тестовой БД и случайным паролем, bind 127.0.0.1. Не поставляется с проектом и не рекомендуется как production patch. Unix socket временной среды не разрешался; loopback TCP с SCRAM сработал. PostgreSQL-версия хоста неизвестна. Приёмка с актуальными патчами PostgreSQL, Python 3.13 и реальными лимитами всё ещё необходима.
- Новые миграции: accounts/0002, events/0002, core/0001, реально применены на PostgreSQL и SQLite tests.
- 34 теста: PostgreSQL 33 passed + 1 intentional SQLite-only skip; SQLite 29 passed + 5 intentional PostgreSQL-only skips. Включено реальное Argon2id хэширование (остальные auth сценарии используют быстрый hasher только в тестах), конкуренция двух claim операций, атомарность, expiry/fencing, race подтвержденного email, scope/отзыв/истечение permissions, weekly recurrence и изменение будущих дат с сохранением ID.
- Scheduler tick и отдельный worker --once реально завершили auth.cleanup со state=done, attempts=1.
- Django check: 0 issues; makemigrations --check --dry-run: no changes.
- Подготовлены .github/workflows/tests.yml и compose.test.yml. GitHub CI / Docker на внешнем сервере не запускались.

## Новая реализация
| Домен | Код | Граница |
|---|---|---|
| M01 / D13.4.2 | Одноразовые HMAC-проверки signup, email нормализация, привязка к серверному UUID flow, 10 мин expiry, 5 попыток, sandbox rate counters, одноразовое завершение signup, уникальность только подтверждённого email, запрет auto-merge, Argon2id, cleanup. | Только доменные операции sandbox с locmem email, без регистрации HTTP и без реальных писем. Для production нужны отдельный ключ, распределённые лимиты public login/reset, outbox, серверные сессии, подтверждение юридических оснований, OAuth, смена email и удаление. |
| M18 / D14.1 | StaffAccess, PermissionGrant (global/event/occurrence), StaffSession metadata, policy проверяет актуальность, MFA timestamp, idle, точный occurrence, отзыв, auth/access version, подтверждённую почту, разграничение финансов и стойки. | **Preauthorization только**, нет фактического TOTP/WebAuthn входа, сессия не создаётся публично, step-up/доменный control/audit и secure bootstrap ещё не готовы. Не открывать CMS/admin до этого. |
| D13.3 | Job с idempotency key, attempts, expiry, priority, PostgreSQL SELECT FOR UPDATE SKIP LOCKED, fencing generation, 30s lease, bounded retry, task atomic completion и обработчик/планировщик как management commands, aging. | Единственный включённый job kind auth.cleanup, нет external jobs, transactional email/payment outbox, provider quotas, heartbeats, reconciliation, ops audit, retention/job history cleanup. Непредсказуемые внешние эффекты не повторять автоматически. |
| M04 | RecurrenceRule/RecurrenceSlot, weekly/every N weeks, локальный Красноярск, bounded materialization 90 дней, уникальные slots, сериализованные изменения правил под event lock, сохранение ID/nominal date, исключения move/cancel, перенос последующих часов. | Только доменные операции, нет scheduler integration для расчёта встреч, CMS/редакционного workflow, сложной политики переноса дня (при смене weekday старые встречи остаются отменёнными, новые имеют новый nominal date), обработка отмены без даты, бизнес-проверка существующих билетов. Нельзя использовать как штатный editor endpoint до этих проверок. |
| CI | Workflow + локальный тестовый compose, точные versions requirements. | Remote CI не запускался, production release gates остаются открыты. |

## Следующая итерация
1. Довести R1 до проверяемой сквозной разработки: session-bound email sandbox UI, password recovery, account privacy/deletion, безопасные отдельные Staff sessions и TOTP/WebAuthn enrollment/verification, recovery codes, action-bound step-up, audit событий.
2. Интегрировать безопасную фоновую материализацию recurring series (bounded cursor, не создавать бесконечные строки; разрешённый период), revision-aware CMS, typed blocks и общие справочники.
3. Реализовать другие утверждённые модули по AGENTS.md. Не открывать реальную регистрацию/платежи/письма до соответствующих юридических и эксплуатационных gates.
4. Production, браузерная визуальная приёмка, нагрузка 10 000, реальный Timeweb и migration dry-run остаются непроверенными.

Решения без одобрения новых продуктовых требований: локальная proof/queue песочница, PostgreSQL 16.2 только для теста, новый CI кандидат, ограниченные интервалы по ТЗ. Без изменений действующего сайта и реальных данных.
