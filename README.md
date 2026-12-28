# fa-graduatework

Исследовательский прототип выпускной квалификационной работы для амбулаторного и послеоперационного сопровождения пациентов. Система состоит из Telegram-бота на `aiogram` и веб-кабинета врача на `React`, `TypeScript` и `Vite`; клинические сценарии задаются декларативными YAML-протоколами. Прототип не является медицинским изделием.

В репозитории, тестах и демонстрационном стенде используются только синтетические данные без реальных персональных и медицинских сведений. Оценка состояния (`ok`, `watch`, `contact_doctor`, `urgent`) выполняется детерминированными правилами в чистом доменном слое без участия языковых моделей. При выявлении опасных симптомов бот выдаёт статическую инструкцию вызвать скорую помощь по номеру 103 или 112.

![Системный контекст C4](docs/diagrams/10_c4_context.png)

## Основные возможности

Пациент подключается к Telegram-боту по одноразовой ссылке-приглашению. Перед началом работы бот предупреждает об особенностях Telegram по 152-ФЗ и запрашивает два раздельных согласия: на напоминания и на передачу данных врачу. В настройках можно задать часовой пояс, тихие часы и показ названий лекарств в уведомлениях, которые по умолчанию скрыты. Пациент отмечает приём, пропуск с причиной или откладывание, проходит опросы `/checkin` и `/visit`, ведёт дневник показателей `/metrics` и ищет ответы в справочнике `/faq`. Для несрочных вопросов с фото работает `/ask`, для отзыва согласия `/stop`, а для необратимого удаления данных `/delete`.

В веб-кабинете врача есть курсорный список пациентов, карточка с показателями приверженности за 30 дней, журнал приёмов за 14 дней, графики показателей и редактор версий индивидуального плана. Отдельно вынесены очередь эскалаций по причинам `miss_streak`, `low_rate`, `red_flag`, `unreachable`, `sla` и `delivery_dead`, консультации с пациентами, сводная панель метрик и обезличенный CSV-экспорт.

Вспомогательный ИИ-помощник врача по умолчанию отключён (`LLM_ENABLED=false`). Если его явно включить на уровне системы и в настройках врача, текст сначала проходит через шлюз деидентификации `DeidentificationGate`. Готовые черновики ответов и сводки перед приёмом проверяет детерминированный выходной фильтр, а интерфейс помечает их как материал, требующий проверки врачом.

Состояние всех сущностей хранится в PostgreSQL 16. Фоновые задачи выполняются через Taskiq и Redis Streams. Чтобы сбой фонового обработчика или перезапуск Redis не приводили к потере заданий, минутный контроль в PostgreSQL повторно ставит в очередь зависшие напоминания, окна приёма, записи `outbox`, просроченные SLA консультаций и задержавшиеся задания генерации ИИ.

![Схема развёртывания Docker Compose и NGINX](docs/diagrams/15_deploy_docker_nginx.png)

## Ограничения прототипа

Telegram выбран ради быстрого подключения пациента без отдельного мобильного приложения, но мессенджер не заменяет защищённую МИС. Обычные чаты с ботами не имеют сквозного шифрования и не соответствуют требованиям к хранению медицинских данных по 152-ФЗ. Команда `/delete` очищает базу и локальный диск прототипа, однако ранее доставленные сообщения остаются на серверах Telegram.

Триаж построен на детерминированных правилах и шаблонах без языковых моделей. Такой подход гарантирует воспроизводимость и исключает галлюцинации на экстренных симптомах, но может не распознать редкие нестандартные формулировки или сложные сочетания жалоб. При нехватке данных или неопределённости движок переводит случай в `contact_doctor`.

Восстановление задач через минутный контроль `sweep_pending_work` защищает от потерь при перезапуске брокера, но добавляет задержку восстановления до 60 с из-за минутного расписания и срока аренды задач. Планировщик `scheduler` при этом работает строго в одной реплике (`replicas: 1`).

Фотографии из консультаций сохраняются в исходном виде на общий локальный том `uploads_data` без объектного хранилища S3, шифрования на диске, удаления EXIF-метаданных и сборки осиротевших файлов. Такая схема ограничивает развёртывание одним хостом.

Расчёт очереди `M/M/c` по формуле Эрланга C опирается на стационарный пуассоновский поток, экспоненциальное время приёма и заданные сценарные параметры. Все 85 виньеток, тестовые пациенты и 30-дневное моделирование синтетические и предназначены для инженерной проверки логики, а не для клинической проверки на реальных пациентах.

## Документация

- [Архитектура, слои серверной части, фоновые обработчики и масштабирование](docs/architecture.md)
- [Модель данных, часовые пояса и удаление по `/delete`](docs/data-model.md)
- [Клиническая безопасность, триаж, красные флаги, ИИ и правовые границы](docs/safety-and-triage.md)
- [REST API, Telegram-бот, CLI и YAML-протоколы](docs/api-and-protocols.md)
- [Тестирование, проверка виньеток, моделирование M/M/c и оценка доставки](docs/testing-and-evaluation.md)
- [Каталог схем и исходников draw.io](docs/diagrams/README.md)

## Быстрый старт в Docker Compose

1. Создайте `.env` на базе `.env.example` и задайте обязательный пароль `POSTGRES_PASSWORD`. В `docker-compose.yml` переменная `POSTGRES_PASSWORD` подставляется в `DATABASE_URL` автоматически (хосты внутри сети Compose: `postgres` и `redis`). При локальном запуске скриптов или API через `.venv` без Docker укажите в `DATABASE_URL` и `REDIS_URL` адрес `localhost`.

Для базового запуска веб-кабинета без Telegram-бота достаточно `POSTGRES_PASSWORD`; порт публикации веб-интерфейса можно изменить переменной `HTTP_PORT` (по умолчанию `80`). Для локальной проверки черновиков и сводок ИИ без внешнего ключа YandexGPT задайте `LLM_ENABLED=true` и `LLM_PROVIDER=fake`. Переменные `TELEGRAM_BOT_TOKEN` и `TELEGRAM_BOT_USERNAME` требуются только при запуске профиля `--profile bot` (для режима `webhook` дополнительно укажите `TELEGRAM_WEBHOOK_URL` и `TELEGRAM_WEBHOOK_SECRET`).

Основные переменные окружения из `.env.example` и `docker-compose.yml`:

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `HTTP_PORT` | `80` | Внешний HTTP-порт сервиса `nginx` в Docker Compose |
| `APP_ENV` | `dev` | Режим среды (`dev`, `test`, `demo`, `prod`) |
| `APP_BASE_URL` | `http://localhost` | Базовый URL для ссылок в уведомлениях врачу |
| `LOG_LEVEL` | `INFO` | Уровень логирования (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |
| `RETENTION_DAYS` | `30` | Срок хранения неактивных карточек до обезличивания |
| `UPLOADS_DIR` | `/data/uploads` | Каталог вложений консультаций |
| `DEMO_CLOCK_OFFSET_SECONDS` | `0` | Смещение виртуальных часов в секундах для тестовых прогонов расписания |
| `POSTGRES_USER` | `adherence` | Пользователь PostgreSQL 16 |
| `POSTGRES_PASSWORD` | пусто | Пароль PostgreSQL (обязателен для Compose; подставляется в `DATABASE_URL`) |
| `POSTGRES_DB` | `adherence` | Имя базы данных PostgreSQL |
| `DATABASE_URL` | `postgresql+asyncpg://adherence:@postgres:5432/adherence` | Строка подключения для локального запуска через `.venv` (укажите `localhost` вместо `postgres`) |
| `REDIS_URL` | `redis://redis:6379/0` | Адрес Redis 7 (при локальном запуске укажите `localhost`) |
| `SESSION_COOKIE_NAME` | `adh_session` | Имя cookie сессии врача |
| `SESSION_TTL_HOURS` | `24` | Время жизни сессии врача в часах |
| `SESSION_COOKIE_SECURE` | `false` | Флаг `Secure` для cookie (в `prod` включён принудительно) |
| `TRUSTED_PROXY_IPS` | `127.0.0.1,::1,172.16.0.0/12,10.0.0.0/8` | Доверенные подсети прокси для заголовка `X-Real-IP` |
| `INVITE_TTL_HOURS` | `72` | Срок действия приглашения пациента |
| `DOCTOR_BIND_TTL_SECONDS` | `900` | Время жизни одноразового токена привязки Telegram врача |
| `TELEGRAM_BOT_TOKEN` | пусто | Токен Telegram-бота (обязателен только для `--profile bot`) |
| `TELEGRAM_BOT_USERNAME` | пусто | Имя бота без символа `@` (нужно для ссылок приглашений и привязки) |
| `TELEGRAM_MODE` | `polling` | Способ получения обновлений (`polling` или `webhook`) |
| `TELEGRAM_WEBHOOK_URL` | пусто | Публичный HTTPS-адрес для режима `webhook` |
| `TELEGRAM_WEBHOOK_SECRET` | пусто | Секрет заголовка `X-Telegram-Bot-Api-Secret-Token` |
| `LLM_ENABLED` | `false` | Глобальное разрешение вспомогательного ИИ |
| `LLM_PROVIDER` | `fake` | Провайдер ИИ (`fake` для локальной заглушки или `yandex_gpt`) |
| `YANDEX_GPT_API_KEY` | пусто | Ключ API YandexGPT |
| `YANDEX_GPT_FOLDER_ID` | пусто | Идентификатор каталога Yandex Cloud |
| `YANDEX_GPT_MODEL_URI` | пусто | Явный URI модели (опционально) |
| `LLM_TIMEOUT_SECONDS` | `15.0` | Таймаут обращения к провайдеру в секундах (в обработчике ограничен сверху лимитом `LLM_TASK_TIMEOUT_SECONDS=15.0` с внутренним бюджетом 70%) |
| `ALLOW_DEMO_SEED` | `false` | Защитный флаг запуска `scripts/seed.py` (в `prod` всегда запрещён) |
| `DEMO_DOCTOR_PASSWORD` | пусто | Необязательный пароль демонстрационных врачей для `scripts/seed.py` |

2. Поднимите стек контейнеров. Перед стартом `api`, `worker` и `scheduler` одноразовый сервис `migrate` автоматически применит `alembic upgrade head`:

```bash
docker compose up -d --build
```

Контейнер `bot` выделен в профиль `bot`, чтобы локальный демонстрационный стенд работал без цикличных перезапусков при пустом `TELEGRAM_BOT_TOKEN`. Для запуска вместе с Telegram-ботом используйте:

```bash
docker compose --profile bot up -d --build
```

После запуска веб-кабинет открывается по адресу `http://localhost` (или `http://localhost:<HTTP_PORT>`), проба готовности доступна на `/api/v1/health/ready`, проба живучести на `/api/v1/health/live`, а проверка прокси на `/nginx-health`. Планировщик `scheduler` всегда работает в единственной реплике (`replicas: 1`).

## Заполнение демонстрационными данными и CLI

Скрипт `scripts/seed.py` идемпотентно загружает три учебных протокола из `protocols/*.yaml`, двух демонстрационных врачей и пять синтетических пациентов. Учётные записи врачей: `doctor1@demo.local` и `doctor2@demo.local` с паролем по умолчанию `DemoDoctor2026!`, который можно переопределить флагом `--doctor-password` или переменной `DEMO_DOCTOR_PASSWORD`. Пациенты с историей за 7-10 дней: `Кудрявцева Н.С. (№101)`, `Гришин А.В. (№102)`, `Терентьев Д.М. (№103)` и `Сафонова О.Г. (№201)`; в статусе `invited` создаётся `Ларина Е.П. (№104)`.

Запуск защищён тремя условиями: `APP_ENV != prod`, `ALLOW_DEMO_SEED=true` и допустимое имя БД. Запрет в `prod` не обходится, а для нестандартного имени БД вне `prod` есть флаг `--allow-non-demo`. В `.env.example` для `ALLOW_DEMO_SEED` задано значение `false`, поэтому без явного разрешения скрипт завершится с кодом 2.

Образ `adherence-backend:local` включает `pyproject.toml`, `alembic.ini`, `src/`, `migrations/`, `prompts/`, `protocols/` и `scripts/`. После запуска `docker compose up -d --build`, когда `postgres` готов и сервис `migrate` применил миграции, демо-данные загружаются одноразовым контейнером с флагом `-e ALLOW_DEMO_SEED=true`:

```bash
docker compose run --rm --no-deps -e ALLOW_DEMO_SEED=true api python scripts/seed.py
```

Локальная проверка защитных условий (`--dry-run`) и запуск через `.venv` (предполагается `DATABASE_URL` с `localhost`):

```powershell
# Windows PowerShell
$env:PYTHONPATH = "src"
$env:ALLOW_DEMO_SEED = "true"
.\.venv\Scripts\python.exe scripts\seed.py --dry-run
.\.venv\Scripts\python.exe scripts\seed.py
```

```bash
# bash
PYTHONPATH=src ALLOW_DEMO_SEED=true python scripts/seed.py --dry-run
PYTHONPATH=src ALLOW_DEMO_SEED=true python scripts/seed.py
```

Административные операции вынесены в CLI `src/cli/main.py` (`create-doctor`, `seed-protocols`, `export-csv`):

```powershell
# Windows PowerShell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m cli.main seed-protocols --protocols-dir protocols
.\.venv\Scripts\python.exe -m cli.main create-doctor --name "Врач Тестов" --email doctor@example.local
.\.venv\Scripts\python.exe -m cli.main export-csv --output reports\export.csv --days 30
```

```bash
# bash
PYTHONPATH=src python -m cli.main seed-protocols --protocols-dir protocols
PYTHONPATH=src python -m cli.main create-doctor --name "Врач Тестов" --email doctor@example.local
PYTHONPATH=src python -m cli.main export-csv --output reports/export.csv --days 30
```

## Проверки и воспроизведение отчётов

Проверки серверной и клиентской частей запускайте последовательно:

```powershell
# Серверная часть (Windows PowerShell)
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe src
.\.venv\Scripts\mypy.exe --strict scripts/seed.py scripts/simulate_days.py scripts/load_test.py scripts/evaluate_vignettes.py scripts/export_openapi.py
$env:PYTHONPATH = "src"; .\.venv\Scripts\python.exe scripts/export_openapi.py --check
.\.venv\Scripts\pytest.exe tests/unit tests/triage_vignettes tests/adapter -x -q

# Интеграционные и сценарные тесты (требуется запущенный Docker)
.\.venv\Scripts\pytest.exe tests/integration tests/scenarios -x -q

# Клиентская часть
npm --prefix web run typecheck
npm --prefix web run lint
npm --prefix web run test
npm --prefix web run build
```

При изменении маршрутов или схем FastAPI необходимо пересобрать спецификацию и типы клиента:

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe scripts\export_openapi.py
npm --prefix web run gen:api
```

Воспроизведение отчётов в каталоге `reports/`:

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe scripts\evaluate_vignettes.py
.\.venv\Scripts\python.exe scripts\simulate_days.py
.\.venv\Scripts\python.exe scripts\load_test.py
```

Актуальные результаты расчётных отчётов:

- Регрессионная проверка на 85 синтетических виньетках (`reports/vignettes_report.md`): статус «Пройдено». Точность 1.0000 на базовом срезе из 47 и расширенном проверочном срезе из 38 виньеток (включая перефразировки, омоглифы и отрицания), полнота по экстренным случаям 1.0000 (28 из 28), 0 занижений любого уровня и 0 завышений, пройдены все 10 проверок защитного перехода к врачу.
- Имитационное моделирование 50 пациентов за 30 дней (`reports/simulation_report.md`): статус «Пройдено». Доставлено 2950 из 2950 напоминаний при 0 потерь и 0 дублей, тихие часы назначены равномерно по всем трём протоколам, зафиксировано 222 переноса, приверженность 80.85%, выполнение вовремя 73.59%, дистанционное разрешение консультаций 76.67% (46 из 60). По сценарной модели M/M/c без поправки `μ` среднее ожидание в очереди снижается на 77.48% (с 30.93 до 6.96 мин) при отведении 23.00% очных визитов; с поправкой `μ_eff = 3.524` визитов/ч на время врача (3 мин/консультация и 2 мин/эскалация) ожидание снижается на 53.92% (до 14.25 мин).
- Оценка производительности материализации и аналитическая FIFO-модель доставки на 200 пациентов за 1 сутки (`reports/load_report.md`): статус «Пройдено». Материализовано и доставлено 2934 слота без потерь и дублей (включая 1000 дополнительных контрольных слотов `_SUPPLEMENTARY_TIMES`). По детерминированной FIFO-модели задержки составили `p50` = 3.875 с, `p95` = 10.506 с, `p99` = 13.586 с и `max` = 21.728 с; 100.00% сообщений уложились в SLA 60 с.

Все три отчёта получены на синтетических данных, имитационном моделировании и аналитических допущениях; подробный разбор границ моделей приведён в [описании тестирования и оценки](docs/testing-and-evaluation.md).
