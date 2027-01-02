# kclc · разработка 2.2

Актуальная ветка интерфейса и приложения — `redesign/kclc-2.2-unified`. После крупных изменений сверяйте и обновляйте именно её. [ТЗ 2.2](docs/kclc_TZ_development_v2.2.md) · [Состояние](docs/implementation-status.md) · [Матрица приёмки](docs/page-acceptance-status.md)

## Интерактивный стенд

На Windows из корня ветки с Python 3.12:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe local_demo.py
```

Это наполненный HTTPS-стенд на [localhost:8443](https://localhost:8443/). Памятка с тестовыми аккаунтами создаётся в `private/local-interactive/accounts-local.html`. Браузер должен доверять сформированному локальному сертификату для сценариев с ключами доступа. Для существующей локальной MySQL с сохранёнными заказами запустите `local_demo.py --workstation` после запуска выделенной БД. [Настройка Windows и MySQL](docs/windows-local-2.2.md)

## Локальный запуск (чистая тестовая БД)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py test
python manage.py runserver 127.0.0.1:8000
```
Этот запуск использует пустую локальную БД. Публичный показ с данными запускается командой `python showcase.py` на [localhost:8000](http://localhost:8000/). Проверка базы доступна по адресу `/healthz/`.

## Документация

- docs/kclc_Master_Specification.md — исторический документ RC3.
- docs/kclc_Review_and_Open_Questions.md — исторический журнал RC3.
- docs/implementation-status.md — реальное покрытие/блокеры и следующий шаг.
- docs/source-provenance.md — происхождение и ограничения исходной миграции.
- AGENTS.md — постоянные инструкции для дальнейшей реализации в Codex.

В production-модуле конфигурации требуется независимо созданный секрет, явный список хостов, PostgreSQL и TLS; это не утверждённая конфигурация Timeweb. Не запускайте на production. Настоящие email, OAuth, оплаты, регистрация, права Staff и CMS ещё не активированы.

## Итерация 02 — проверка PostgreSQL и доменные сервисы

Тестовая PostgreSQL: `docker compose -f compose.test.yml up -d` с переменной KCLC_TEST_DB_PASSWORD; установите DB_NAME=kclc_ci, DB_USER=kclc_ci, DB_HOST=127.0.0.1, DB_PORT=55439 и DB_PASSWORD, соответствующий тестовой БД. Используйте только изолированную тестовую среду. Данные в tmpfs не сохраняются при пересоздании контейнера. Выполните migrate и test. Workflow .github/workflows/tests.yml подготовлен, но удалённый GitHub CI пока не запускался.

После миграций PostgreSQL можно запустить `python manage.py schedule_kclc_jobs`, затем `python manage.py run_kclc_worker --once`; повторное расписание одного часа идемпотентно. Обработчик выполняет локальные задачи, включая очистку подтверждений и проверку тестовых операций. Запуск планировщика по расписанию отдельно конфигурируется в будущей среде.

Email proof, scoped Staff policy и recurrence доступны как доменные сервисы. На момент итерации 02 публичный вход и CMS **ещё не были открыты**, поскольку реальный MFA, права изменения, step-up, аудит, привязка серверных сессий, доставка и юридические гейты ещё не завершены. Email proof включается только в development с KCLC_AUTH_SANDBOX=1 и in-memory email backend; реальные письма не отправляются. Production флаг выключен.

Диагностика итерации и следующий этап — docs/iteration-02.md.

## Итерация 03 — SSR функций аккаунта (только sandbox)

См. docs/iteration-03.md. В development можно явно включить `KCLC_AUTH_SANDBOX=1`; маршруты /accounts/signup/, /accounts/login/ и /profile/ (при авторизации) доступны только локально. Почта locmem остаётся в памяти процесса, поэтому весь сценарий удобнее проверять автоматическими тестами. **Не вводите реальные данные.** Флаг production выключен; соцвход, recovery, Staff/MFA, почтовый провайдер и юридические гейты ещё не готовы.

Для работы в Codex подключите этот Git-репозиторий (не исходный архив старого сайта) в приватное GitHub-хранилище. Начальная инструкция для любой новой задачи — AGENTS.md, ТЗ, docs/implementation-status.md и текущая ветка rebuild/kclc-rc3. Не сохраняйте реальные пароли, .env, журналы и данные production в Git.
