# Audit service

Append-only журнал действий. Собственная БД PostgreSQL `audit`, durable JetStream consumers,
поиск для `admin`, SQL-фильтрация пространств, потоковый CSV и фоновые экспорты в S3.

## Запуск

Из корня репозитория (PowerShell; сначала создайте `.venv`, если её нет):

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --keyring-provider disabled -e './services/audit[dev]'
$env:DATABASE_URL='postgresql+asyncpg://consultant:consultant@localhost:5432/audit'
$env:NATS_URL='nats://localhost:4222'
$env:NATS_STREAM='CONSULTANT'
$env:AUTH_DEV_MODE='true'
$env:RETRY_PATH='./services/audit/var/audit-retry.sqlite3'
.venv\Scripts\python.exe -m alembic -c services/audit/alembic.ini upgrade head
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir services/audit --host 0.0.0.0 --port 8087
```

Миграции выполняются отдельно перед запуском. Повторный `upgrade head` ничего не меняет.
Сервис не создаёт и не изменяет общий NATS stream. Он должен существовать заранее.
Подписки выбираются из subjects существующего stream: `documents.>`, `ingest.>`, `chat.>`,
`access.>`, `models.>` и соответствующие варианты с префиксом `events.` из AsyncAPI.
Все подписки durable, `DeliverPolicy.ALL`, explicit ack. Повторные сообщения безопасны.

```powershell
docker build -t consultant-audit services/audit
```

Контейнер слушает 8087. Передайте env и постоянный volume в `/data` для локальных retry/DLQ.
Dockerfile запускается от пользователя `audit`, healthcheck проверяет `/healthz`.

## Переменные окружения

| Переменная | Значение / назначение |
|---|---|
| `DATABASE_URL` | Только база `audit`; локальный dev default указан в примере выше |
| `NATS_URL`, `NATS_STREAM` | Dev: `nats://localhost:4222`, `CONSULTANT` |
| `REDIS_URL` | Dev: `redis://localhost:6379/0`; сервису Redis для работы не нужен |
| `AUTH_DEV_MODE` | По умолчанию `false`; `true` включает `X-Dev-User` |
| `ACT_KEYS` | JSON-объект `{kid: public_pem}`; ключи EdDSA/RS256 |
| `ACT_AUDIENCE`, `ACT_ISSUER` | Audience по умолчанию `audit`, issuer опционален |
| `AUDIT_RETENTION_DAYS` | 365; удаляются только целые месяцы, полностью старше границы |
| `RETRY_PATH` | `./var/audit-retry.sqlite3`, в Docker `/data/audit-retry.sqlite3` |
| `LOG_LEVEL` | `INFO` |
| `S3_ENDPOINT_URL` | Адрес внутреннего S3/moto; обязателен для фонового экспорта; внешнего default нет |
| `S3_BUCKET` | `audit-exports`; создаётся оператором заранее |
| `S3_REGION` | `us-east-1` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Только из окружения/стандартного провайдера credentials boto3 |

Все значения подключения с localhost и credentials `consultant` предназначены только для dev.
В production отключите dev-auth, передайте ключи JWT, отдельные credentials БД и S3.
Принимается `X-Act-Token`, а также `Authorization: Bearer ...` по OpenAPI.
JWT проверяется по подписи, audience, exp, iat и опциональному issuer; требуется роль `admin`.

## Примеры API

```sh
curl -H 'X-Dev-User: admin:admin:hr' 'http://localhost:8087/v1/events?limit=50&action=document.deleted'
curl -H 'X-Dev-User: admin:admin:hr' 'http://localhost:8087/v1/events/event-1'
curl -H 'X-Dev-User: admin:admin:hr' 'http://localhost:8087/v1/events/export?from=2026-12-01T00:00:00Z&to=2027-01-01T00:00:00Z'
curl -X POST -H 'Content-Type: application/json' -H 'X-Dev-User: admin:admin:hr' \
  -d '{"events":[{"event_id":"event-1","occurred_at":"2026-12-01T10:00:00Z","action":"document.deleted","outcome":"success","entity_type":"document","entity_id":"doc-1","details":{"space_id":"hr"}}]}' \
  http://localhost:8087/internal/v1/events
curl http://localhost:8087/healthz
curl http://localhost:8087/readyz
curl http://localhost:8087/metrics
```

Список поддерживает `actor_id`, `action`, `entity_type`, `entity_id`, `outcome`, `from`, `to`, `cursor`,
`limit` (1–200). Порядок: `(occurred_at DESC, event_id DESC)`. Следующую страницу запрашивают с
возвращённым `next_cursor` и теми же фильтрами. Границы периода включительные.
Резервный POST принимает до 500 уже нормализованных AuditEvent и дедуплицирует по `event_id`;
ключом идемпотентности является сам event_id, дополнительных обязательных заголовков нет.

Все пространства записи должны входить в `spaces` act-токена. Это условие проверяется в SQL
для списка, прямого id и обоих режимов экспорта. Чужой id возвращает 404.
События с несколькими пространствами требуют разрешения на каждое. События без пространств,
относящиеся к глобальным действиям, доступны `admin`. Для scoped-событий без пространства
используется последнее известное пространство документа из собственного журнала; если его
нет, запись сохраняется со scope=NULL и скрыта от чтения (fail closed).

## Маппинг и PII

| CloudEvent type | action |
|---|---|
| `documents.version.created.v1` | `document.uploaded` |
| `documents.metadata.updated.v1` | `document.metadata.updated` |
| `documents.deleted.v1` | `document.deleted` |
| `ingest.stage.changed.v1` | `ingest.stage.changed` |
| `ingest.completed.v1` | `document.indexed` |
| `ingest.failed.v1` | `ingest.failed` |
| `chat.message.completed.v1` | `chat.answered` |
| `access.policy.changed.v1` | `policy.changed` |
| `models.usage.recorded.v1` | `models.usage.recorded` |

Неизвестный корректный тип сохраняется как action без суффикса `.vN`.
Outcome: `denied` для явно отклонённого действия; `failure` для `.failed`, `status=failed`,
`finish_reason=error`, `outcome=failure`; иначе `success`.
Actor берётся из `data.actor`, затем `user_id`, иначе это service-источник.
Для document-действий entity — документ; для ingest — job; для chat — session;
для policy.changed — policy; для остальных используется доступный id из данных.
Trace извлекается из CloudEvents traceparent; HTTP-запросы получают `X-Trace-Id`.

Ключи `content`, `text`, `question`, `message` удаляются рекурсивно, без учёта регистра,
включая вложенные объекты и массивы. Очистка одинакова для шины и резервного POST,
происходит до хранения журнала, retry или DLQ. Сырые конверты не сохраняются.

## Неизменяемость, retry и retention

`events` партиционирована по UTC-месяцам. PostgreSQL требует включения partition key в PK,
поэтому физический PK — `(event_id, occurred_at)`, а глобальная дедупликация обеспечена
`consumed_events(event_id PK)` через `INSERT ... ON CONFLICT(event_id) DO NOTHING`.
Маркер и строка журнала вставляются одной транзакцией. Маркеры сохраняются, чтобы старый replay
не восстановил удалённую retention-партицию с уже известным событием.
Триггеры запрещают UPDATE/DELETE строк, включая прямой доступ к дочерней партиции;
TRUNCATE родительской таблицы также запрещён. API изменения или удаления нет.
Оператор с DDL-правами может выполнить drop старых партиций: это предусмотренный retention.
Новые месяцы создаются при вставке и фоновой задачей, retention проверяется раз в час.

При ошибке PostgreSQL нормализованный очищенный AuditEvent, event_id, число попыток,
время следующей попытки и **тип** ошибки записываются в локальную SQLite-таблицу `retry`.
Она принадлежит audit и не зависит от доступности PostgreSQL. SQLite используется только
для дискового аварийного буфера, основная БД сервиса — PostgreSQL с async SQLAlchemy.
Сначала durable commit в retry (WAL, synchronous=FULL), затем NATS ack.
Если диск также недоступен, ack не выполняется и JetStream сохраняет сообщение для redelivery.
После первоначальной ошибки выполняются повторы через 1, 2, 4, 8 секунд;
пятая неудачная попытка переносит запись в локальную таблицу `dlq`.
При некорректном CloudEvent — пять доставок, затем в DLQ только SHA-256 исходных байтов.
Ручной replay DLQ выполняет оператор; отдельный endpoint не добавлен, поскольку его нет в контракте.
Один процесс должен владеть одним retry-файлом; для реплик нужны отдельные постоянные volumes.

## Экспорт и наблюдаемость

До 50 000 строк включительно — поток CSV с server-side cursor, без накопления выборки в памяти.
Значения защищены от spreadsheet formula injection. Более 50 000 — 202 с `export_id`,
задача в `export_jobs`. Фоновый worker потоково пишет временный файл, загружает его в S3,
сохраняет `file_key`, `rows`, `finished_at`, status=`completed`.
Row lock с SKIP LOCKED предотвращает одновременную обработку задания; при сбое задача остаётся
queued и повторяется. Нужен writable temp directory с местом под CSV.
Когда S3 credentials доступны, 202 также содержит `download_url` (действует час, до готовности
объекта GET может вернуть 404). Контракт не содержит endpoint статуса/обновления ссылки;
для долгих задач оператор получает готовый объект по `export_jobs.file_key`.
Без настроенного S3 большие задания остаются queued; малые CSV работают без S3.

`/healthz` — процесс жив. `/readyz` — доступны таблицы БД, JetStream consumer и локальный буфер.
Метрики: `audit_http_requests_total`, `audit_http_request_duration_seconds`,
`audit_write_errors_total`, `audit_dead_letters_total`, `audit_retry_depth`, `audit_dlq_depth`.
Логи JSON содержат trace_id; тела запросов и сырые ошибки/SQL с данными не логируются.

## Проверки

```powershell
.venv\Scripts\python.exe -m pytest services/audit/tests
# Интеграционные тесты используют отдельную подготовленную БД audit:
$env:AUDIT_TEST_DATABASE_URL=$env:DATABASE_URL
.venv\Scripts\python.exe -m pytest services/audit/tests/test_postgres.py
```

Интеграционные тесты без `AUDIT_TEST_DATABASE_URL` пропускаются. БД должна быть мигрирована;
тестовые записи имеют случайные id и удаляются обычной retention, так как журнал неизменяем.
Есть проверки PII, всех известных и неизвестных типов событий, outcome, auth/dev-auth,
контрактных operationId, схемы ответа, ACL, двойной доставки, SQL UPDATE/DELETE,
CSV, перезапуска retry и перехода в DLQ.
По заданию тесты, Docker build и инфраструктурные smoke-проверки при реализации не запускались.
