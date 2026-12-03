# documents

Владелец PostgreSQL БД `docs` и S3-бакета `docs`. Метаданные, версии, wiki-контент,
каталог, навигация и проекция обработки. Парсинг и индексацию выполняет ingest.

## Папки и метаданные B2

Миграция `documents_0002` добавляет `folders`, `documents.department`, `folder_id`
и nullable JSONB `owner`. Владелец фиксируется при создании как `{id: sub,
display_name: name || sub}` из проверенного act-токена; в dev display_name равен id.
Старые документы сохраняют `owner=null`; PATCH владельца не меняет.
`current_version` возвращается для каждого документа, включая ожидающий обработки.

`GET /v1/folders?space_id=hr` возвращает плоское дерево пространства;
`parent_id` сужает его до непосредственных детей. Пространство вне scope даёт 403,
папка вне scope при обращении по id — 404. Мутации доступны только admin.
`document_count` считается SQL-запросом по непосредственным документам папки
с теми же ACL/статусными фильтрами, что и каталог; подпапки не суммируются.

Удаление папки с живыми документами (включая скрытые ACL) или подпапками даёт
409 `FOLDER_NOT_EMPTY`. Документы не удаляются и не перемещаются.
Если остались только soft-deleted документы, папку можно удалить, их `folder_id`
обнуляется FK `ON DELETE SET NULL`. Дубли имени среди детей одного родителя,
включая корень с `parent_id=NULL`, дают 409 `FOLDER_EXISTS`.
Перенос в себя/потомка даёт 409 `FOLDER_CYCLE`; родитель из другого пространства — 404.

Создание и удаление публикуют `documents.folder.created.v1` и
`documents.folder.deleted.v1` через outbox в той же транзакции. Конверт и поля
actor/occurred_at/correlation_id используют существующий формат `documents.*`.
Stream NATS должен принимать эти subjects. Переименование/перенос отдельного
события папки не создаёт.

Документы принимают `department` и `folder_id`; каталог фильтруется по ним.
`PATCH {"folder_id":null}` переносит документ в корень. При смене пространства
без явного `folder_id` прежняя папка сбрасывается; явная папка должна принадлежать
новому пространству. Изменения документов сохраняют прежний механизм ETag и outbox.

```sh
curl -X POST http://localhost:8082/v1/folders \
  -H 'X-Dev-User: alice:admin:hr' -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: f49d7267-c09e-4578-84cf-c8b7250f03b4' \
  -d '{"space_id":"hr","name":"Policies"}'
curl 'http://localhost:8082/v1/folders?space_id=hr' -H 'X-Dev-User: alice:employee:hr'
curl -X PATCH http://localhost:8082/v1/folders/<folder_id> \
  -H 'X-Dev-User: alice:admin:hr' -H 'Content-Type: application/json' \
  -d '{"name":"New name","parent_id":null}'
curl -X DELETE http://localhost:8082/v1/folders/<folder_id> -H 'X-Dev-User: alice:admin:hr'
```

## Запуск

Из `services/documents`, Python 3.12, зависимости из общей `.venv`:

```powershell
..\..\.venv\Scripts\python.exe -m pip install --keyring-provider disabled -e ".[dev]"
$env:DATABASE_URL = "postgresql+asyncpg://consultant:consultant@localhost:5432/docs"
$env:AUTH_DEV_MODE = "true"
$env:S3_ENDPOINT_URL = "http://localhost:5000"
$env:S3_ACCESS_KEY = "dev"
$env:S3_SECRET_KEY = "dev"
..\..\.venv\Scripts\python.exe -m alembic upgrade head
..\..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8082
```

Docker build: `docker build -t consultant-documents services/documents` из корня.
Миграции запускаются отдельным шагом до старта HTTP-процесса:
`docker run --rm --env-file <локальный-файл-переменных> consultant-documents alembic upgrade head`.
`alembic upgrade head` повторно не применяет уже записанную ревизию.
Compose изменяет лид; инфраструктура должна предоставить PostgreSQL, S3 и NATS JetStream.
На старте сервис сам создаёт отсутствующий бакет `docs`. Отсутствующий общий stream
NATS не создаётся сервисом: инфраструктура должна включить публикуемые и потребляемые subjects.

## Переменные окружения

| Переменная | Dev-значение / назначение |
| --- | --- |
| `ENV` | `dev`; вне dev запрещены демонстрационные учётные данные и dev-auth |
| `DATABASE_URL` | `postgresql+asyncpg://consultant:consultant@localhost:5432/docs` |
| `S3_ENDPOINT_URL` | `http://localhost:5000`; локальный moto/MinIO |
| `S3_REGION` | `us-east-1` |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | `dev`; в production обязательно из env |
| `NATS_URL` | `nats://localhost:4222` |
| `NATS_STREAM` | `CONSULTANT`; имя предварительно созданного JetStream stream |
| `EVENTS_ENABLED` | `true`; `false` только для изолированных тестов |
| `AUTH_DEV_MODE` | `false`; явно включать только в dev |
| `ACT_KEYS` | JSON `{ "kid": "PEM public key" }` для EdDSA/RS256 |
| `ACT_ISSUER` | `access` |
| `ACT_AUDIENCE` | `documents` |
| `LOG_LEVEL` | `INFO` |
| `TEST_DATABASE_URL` | тестовая БД `docs_test` или `docs`; каждая фикстура создаёт отдельную схему |

Dev-auth: `X-Dev-User: alice:admin:hr,finance`.
При `AUTH_DEV_MODE=true` также принимается `X-Dev-Service: <name>`: вызывающий
получает `id=<name>`, `service=true`, без ролей и пространств. Этот заголовок имеет
приоритет над `X-Dev-User` и act-токеном; пустое имя даёт 401.
Для внутреннего PUT используйте `X-Dev-Service: ingest`: роль `viewer` не нужна,
пространство берётся из целевого документа только для этого вызова, существующие
SQL-проверки документа и пространства сохраняются. Другие имена сервисов получают 403.
Публичные эндпоинты сохраняют проверки ролей и пространств.
`X-Dev-Service` запрещён в production: требуется `AUTH_DEV_MODE=false`, при котором
оба dev-заголовка игнорируются, в том числе на `/internal/**`; без act-токена — 401.
При `ENV`, отличном от `dev`, настройки запрещают включать `AUTH_DEV_MODE`.
Production: подпись `X-Act-Token`, также поддержан `Authorization: Bearer ...` из OpenAPI.
Обязательные JWT claims: `sub`, `iss`, `aud`, `iat`, `exp`; `roles`, `spaces`, `groups` — массивы строк.
Вне dev-режима внутренний PUT требует подписанного act-токена `sub=ingest`, `actor_type=service`,
`aud=documents`, `spaces` с целевым пространством. `X-Dev-User` для внутреннего API не принимается.
Сетевое mTLS обеспечивает инфраструктура.

## Пример двухшаговой загрузки

```sh
curl -X POST http://localhost:8082/v1/uploads \
  -H 'Content-Type: application/json' \
  -H 'X-Dev-User: alice:admin:hr' \
  -H 'Idempotency-Key: 8feee3d1-b7a8-4dcb-b1de-0bf3b8ad50dc' \
  -d '{"file_name":"policy.pdf","mime":"application/pdf","size_bytes":1234}'

# Использовать presigned_url и headers из ответа, размер должен совпасть с файлом.
curl -X PUT '<presigned_url>' -H 'Content-Type: application/pdf' \
  -H 'Content-Length: 1234' --data-binary @policy.pdf

curl -X POST http://localhost:8082/v1/documents \
  -H 'Content-Type: application/json' -H 'X-Dev-User: alice:admin:hr' \
  -H 'Idempotency-Key: 9c66f163-18fa-450f-84f3-ed46f3774c9b' \
  -d '{"upload_id":"<upload_id>","space_id":"hr","title":"Policy","doc_type":"policy"}'

curl -i http://localhost:8082/v1/documents/<document_id> -H 'X-Dev-User: alice:admin:hr'

curl -X PATCH http://localhost:8082/v1/documents/<document_id> \
  -H 'X-Dev-User: alice:admin:hr' -H 'Content-Type: application/json' \
  -H 'If-Match: "<etag from GET>"' -d '{"title":"Updated policy"}'
```

Создающие POST используют UUID `Idempotency-Key`; повтор с тем же телом возвращает
сохранённый ответ. Иное тело с тем же ключом даёт 409 `IDEMPOTENCY_CONFLICT`.
Область ключа — пользователь + операция + документ для создания версии.
Повтор просроченного upload ticket возвращает исходный ticket; для новой загрузки нужен новый ключ.

## Контент и события

Внутренний PUT `/internal/v1/documents/{id}/versions/{no}/content` принимает
`markdown`, `toc`, `chunk_anchors`, `page_count`. Якоря должны существовать в markup как `id="..."`.
Хеш вычисляется по каноническому JSON всего контента. Повтор равного хеша — 204;
замена контента готовой/архивной версии — 409. PUT не публикует версию.

Документ и outbox записываются одной транзакцией. Relay ждёт publish-ack JetStream,
передаёт `Nats-Msg-Id`, затем помечает событие. После пяти ошибок публикации — `dead_letters`.
На приёме `consumed_events` вставляется через `ON CONFLICT DO NOTHING` в той же
транзакции, что смена статуса. Ack отправляется после commit. Пять попыток с backoff,
после них DLQ и terminal ack. Повторная доставка и поздние progress-события не откатывают готовую версию.

Публикуются `documents.version.created.v1`, `documents.metadata.updated.v1`, `documents.deleted.v1`.
Потребляются `ingest.completed.v1`, `ingest.failed.v1`, `ingest.stage.changed.v1`, `access.policy.changed.v1`.
Только completed выставляет `is_current=true`, архивирует прежнюю версию и обновляет
`current_version_id`. Пока новая версия обрабатывается, читатель получает прежний контент.
При окончательной ошибке документ скрывается от читателей; администратор видит ошибку в `/status`.

ACL (`spaces`, дополнительные roles/groups, статус, soft-delete) применяется в SQL.
Admin также ограничен `spaces` act-токена. batchResolve не сообщает, существует ли
недоступный id. Кэши related (600 секунд) и references (300 секунд) ограничены в памяти;
каждое обращение повторно проверяет видимость в SQL. Пространства — локальная проекция;
неизвестное пространство создаётся с `slug=title=id` и предупреждением. `doc_count`
хранится транзакционно; API считает только видимые пользователю документы.

## Проверки

```powershell
$env:TEST_DATABASE_URL = "postgresql+asyncpg://consultant:consultant@localhost:5432/docs_test"
..\..\.venv\Scripts\python.exe -m pytest tests --cov=app.domain --cov-report=term-missing
```

Тесты включают fake ObjectStore, проверку OpenAPI-схем, SHA-256/дедуп, версии,
ACL и batchResolve, ETag, контент/якоря, проекцию пространств, двойную доставку,
progress, outbox retries/DLQ, readiness и закрытый dev-auth. Без `TEST_DATABASE_URL`
интеграционные тесты явно пропускаются, независимые проверки остаются доступны.
Сервис и Python/pytest в текущей песочнице не запускались по указанию пользователя.

`/healthz` — `text/plain: ok`; `/readyz` проверяет БД/миграцию, бакет и event worker;
`/metrics` — Prometheus, включая `documents_dead_letters_total`.
Логи JSON содержат `trace_id`; ошибки — `application/problem+json`.

## Ограничения для приёмки

- Нужна интеграционная проверка миграции на пустой БД и повторного `upgrade head`,
  Docker build/smoke, запуска тестов и покрытия домена >=70%; здесь они не выполнялись.
- Список разрешённых для чтения документов не содержит AsyncAPI и схем двух входящих
  событий. До согласования доступа обработчики предполагают `data.action=space_created|space_deleted`,
  `space_id`, `title`, `slug` (либо `space.title/slug`) для access; `document_id`,
  `version_id`, `job_id`, `stage`, `progress`, `occurred_at` для stage changed;
  стандартный CloudEvents 1.0 с расширением `correlationid`. Точная совместимость требует сверки с лидом.
- Копия S3, оставшаяся после rollback БД/отклонения дубликата, требует внешнего сборщика
  сирот. Физический purge по retention и очистка использованных upload-объектов не входят в этот модуль;
  удаление сейчас мягкое с событием `purge_after` через 30 дней.
- doc_links обслуживает навигацию по существующим локальным связям. Публичного API
  редактирования связей контракт не содержит; парсинг ссылок из markdown здесь не выполняется.
