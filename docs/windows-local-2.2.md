# Локальный запуск KCLC на Windows

Команды выполняются в PowerShell из папки `KCLC`, где находится `manage.py`. Для этого рабочего места подготовлены Python 3.12.10 x64, виртуальное окружение `.venv`, MySQL 8.4 и PostgreSQL 16.11. Бинарники, локальные базы и журналы находятся в игнорируемом Git каталоге `private/windows-runtime`.

## Интерактивная версия с аккаунтами

```powershell
.\.venv\Scripts\python.exe local_demo.py --workstation
```

Для этой команды требуется уже подготовленный экземпляр `kclc_interactive` на `127.0.0.1:55308`. Скрипт проверяет точный адрес и имя базы, применяет миграции, загружает содержимое каталога и запускает HTTPS на [localhost:8443](https://localhost:8443/). Памятка с тестовыми аккаунтами хранится в `private/windows-runtime/staff-demo/accounts-local.html`.

На свежей копии ветки запустите `local_demo.py` без флагов. Он создаст собственную SQLite в `private/local-interactive`, загрузит наполнение, создаст тестовые аккаунты и билет. Для параллельной проверки используйте `--port 8446`. Для запуска с чистого клона достаточно Python и зависимостей из README.

## Публичный показ

Подготовленный MySQL-контур показа слушает `127.0.0.1:55307`. Он использует отдельную базу `kclc_showcase` и каталог `private/demo-mysql`. Для запуска после старта локального MySQL:

```powershell
$env:DB_HOST = '127.0.0.1'
$env:DB_PORT = '55307'
$env:DB_USER = 'kclc_showcase'
$env:DB_PASSWORD = (Get-Content -Raw -LiteralPath .\private\windows-runtime\mysql\showcase-password).Trim()
.\.venv\Scripts\python.exe showcase.py --mysql
```

Если экземпляр MySQL остановлен, запустите его в отдельном окне PowerShell:

```powershell
$runtime = (Resolve-Path .\private\windows-runtime\mysql).Path
$mysql = Join-Path $runtime 'mysql-8.4.13-winx64'
& "$mysql\bin\mysqld.exe" --no-defaults "--basedir=$mysql" "--datadir=$runtime\showcase-data" --bind-address=127.0.0.1 --port=55307 --mysqlx=OFF --console
```

Для нового виртуального окружения установите также `pip install -r requirements-mysql.txt`. Для быстрого показа на SQLite можно запустить:

```powershell
.\.venv\Scripts\python.exe showcase.py
```

Откройте [localhost:8000](http://localhost:8000/). Остановить запущенный в консоли процесс можно через Ctrl+C. Показ на SQLite хранит наполнение в `private/demo`. Гостевые заказы, личный кабинет, Staff и платежи проверяются в отдельной тестовой среде. На публичном демо вход Staff возвращает 404.

## Тестовый MySQL

Настройки разработки поддерживают `DB_ENGINE=mysql`. Укажите `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER` и `DB_PASSWORD`. Для обычного `manage.py test` Django создаёт свою БД, поэтому тестовой учётке нужен доступ к соответствующей базе `test_<DB_NAME>`.

На этом компьютере для автоматических проверок используется обособленный экземпляр `127.0.0.1:55306`, база `kclc_mysql_probe` и учётка `kclc_probe`. Прогоны этого среза явно задают Django TEST NAME равным имени этой одноразовой базы и используют `--keepdb`. База показа на порту 55307 в прогонах не используется.

## Тестовый PostgreSQL

PostgreSQL слушает `127.0.0.1:55439`. Если локальный процесс остановлен, запустите его в отдельном окне PowerShell:

```powershell
& .\private\windows-runtime\pgsql\bin\postgres.exe -D .\private\windows-runtime\pgdata -h 127.0.0.1 -p 55439
```

В другом окне PowerShell:

```powershell
$env:DJANGO_SETTINGS_MODULE = 'kclc.settings.development'
$env:DB_NAME = 'kclc_ci'
$env:DB_HOST = '127.0.0.1'
$env:DB_PORT = '55439'
$env:DB_USER = 'kclc_ci'
$env:DB_PASSWORD = (Get-Content -Raw -LiteralPath .\private\windows-runtime\pg-password).Trim()
.\.venv\Scripts\python.exe manage.py migrate --noinput
.\.venv\Scripts\python.exe manage.py test --noinput
```

Миграции применяются к локальной `kclc_ci`. Django использует отдельную `test_kclc_ci` для тестов. При выполнении из изолированной оболочки Codex команда с TCP-подключением к loopback требует сетевого режима оболочки. Для тестов используются вымышленные данные, почта в памяти и симулятор платежей.

## Браузерные сценарии

Для подготовленной `.venv` установлены Playwright и zxing-cpp. После настройки переменных PostgreSQL можно выбрать установленный Chrome:

```powershell
$env:CHROMIUM_PATH = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
.\.venv\Scripts\python.exe manage.py test --noinput scripts.staff_browser scripts.recovery_browser scripts.home_browser scripts.menu_browser scripts.calendar_browser scripts.conference_demo
```

Этот набор поднимает локальный HTTPS в процессе теста. Общий тестовый сервер использует краткоживущий самоподписанный сертификат, загрузка которого адаптирована для Windows. Скрипты `scripts/demo.py` и `scripts/pitr.py` по-прежнему используют Unix-инструменты.

## Проверки первого Windows-среза

Итоговые проверки после адаптации MySQL приведены в [плане переноса](timeweb-migration-2.2.md#локальная-адаптация-mysql).

- В `kclc_ci` применены 93 миграции. Django system check и проверка незаписанных изменений схемы прошли. На localhost публичные маршруты и `/healthz/` вернули HTTP 200.
- На PostgreSQL проверены все 294 теста Django: 293 прошли, один сценарий отказа фонового процесса на SQLite пропущен ожидаемо. Итоговый прогон выполнен в трёх раздельных тестовых БД: аккаунты (70), билеты и платежи (78), публичный сайт, CMS и системные сценарии (146).
- В Chrome проверены главная, афиша, «О церкви», первый визит, «Альфа», медиатека и документы на ширинах 320, 390, 768, 1024, 1440 и 1920 px. Все 42 сочетания открылись с одним главным заголовком и без горизонтального переполнения.
- Пройдены шесть браузерных репетиций на PostgreSQL: Staff, восстановление TOTP, главная, меню, календарь и конференция. Конференция включает гостевой заказ, оплату через симулятор, чтение QR из браузера, повторный отказ в допуске и сверку. Staff прошёл отдельным повтором после `ERR_NETWORK_CHANGED` в групповом прогоне.
- Локальная разработка в Windows теперь использует блокировку файла хранилища обложек средствами Windows и системные Arial/Times New Roman для PDF-билетов и изображений стиха. Предыдущий запуск выявил зависимости этих сценариев от Unix-блокировки и путей к DejaVu.
