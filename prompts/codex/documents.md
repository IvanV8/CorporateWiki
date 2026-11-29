Ты реализуешь сервис `documents` в репозитории `consultant` (текущий каталог — worktree `feat/documents`).

## Прочитай (в этом порядке, только это)

1. `AGENTS.md`.
2. `docs/briefs/02-documents.md` — твоё ТЗ.
3. `contracts/openapi/documents-service.yaml` — внешний контракт, менять нельзя.
4. `ARCHITECTURE.md` — только §5, §6.1, §6.3, §10, §11.
5. `contracts/schemas/documents.version.created.v1.json`, `documents.metadata.updated.v1.json`,
   `documents.deleted.v1.json`, `ingest.completed.v1.json`, `ingest.failed.v1.json`.

## Задача

Библиотека документов и wiki: метаданные, версии, контент, presigned-загрузка в S3,
каталог, обратные ссылки, read-model статуса обработки. Владелец БД `docs` и бакета `docs`.
Стартовая точка — `services/_template/`.

## Обязательно

- Все эндпоинты контракта + внутренний `PUT /internal/v1/documents/{id}/versions/{no}/content`
  `{markdown, toc[], chunk_anchors[], page_count}` → 204, идемпотентно по `content_hash`.
  Его вызывает `ingest` после парсинга; в публичный контракт он не входит.
- **Проекция пространств:** таблица `spaces(id, slug, title, doc_count)`. Заполняется
  событием `access.policy.changed.v1` (`space_created`), а при создании документа
  в неизвестном пространстве — лениво (`slug=title=space_id`), с предупреждением в лог.
  `GET /v1/spaces` отдаёт пространства, видимые в ACL-скоупе пользователя.
- Публикуй события через outbox в той же транзакции, что и доменное изменение.
- Потребляй `ingest.completed.v1` / `ingest.failed.v1` / `ingest.stage.changed.v1`,
  переключая `is_current` и `status` идемпотентно.
- Дедупликация по `sha256` → 409 `DUPLICATE_CONTENT` с `existing_document_id`.
- ACL: документы и `batchResolve` не раскрывают чужие пространства (для недоступных —
  `accessible:false` без `title`).
- `ETag` + `If-Match` для `PATCH`: без заголовка 422, устаревший 412.
- Свои тесты в `services/documents/tests/`: загрузка с фейковым `ObjectStore`, дедуп,
  версии, `batchResolve` ACL, контент с якорями, двойная доставка `ingest.completed`.
- README сервиса.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `ARCHITECTURE.md`.
- Менять `deploy/**` — блок compose добавит лид (иначе конфликт трёх веток).
- Парсить файлы и считать эмбеддинги — это `ingest`.
- Ходить в БД других сервисов.
- Отдавать presigned URL дольше 15 минут.

## Порядок работы

1. План 10–15 строк.
2. Модель → миграции → S3-клиент → домен → API → события/подписки.
3. Самопроверка по чек-листу, затем отчёт по `AGENTS.md` §10.

## Проверка

Запускать сервис и `pytest` **не нужно**: в этой песочнице Python-инструменты падают
(DLL/ssl), приёмочные тесты прогоняет лид. Сверься сам:

- все `operationId` контракта на месте, эндпоинты не расширены;
- дедуп по `sha256` → 409 `DUPLICATE_CONTENT`; `If-Match` → 422/412;
- `is_current` переключается **только** по событию `ingest.completed.v1`, в одной транзакции;
- `batchResolve` не отдаёт название документа вне ACL-скоупа;
- бакет `docs` создаётся при старте, если его нет.

Контракт противоречит брифу → `CONTRACT CHANGE REQUEST`, не правь контракт сам.
