# Сервис: documents

**Волна:** 1 · **Контракт:** [`contracts/openapi/documents-service.yaml`](../../contracts/openapi/documents-service.yaml)
**События:** публикует `documents.version.created.v1`, `documents.metadata.updated.v1`,
`documents.deleted.v1`; потребляет `ingest.stage.changed.v1`, `ingest.completed.v1`,
`ingest.failed.v1`, `access.policy.changed.v1` · **Правила:** [`AGENTS.md`](../../AGENTS.md)

## Задача

Библиотека документов и wiki: метаданные, версии, отрендеренный контент, загрузка файлов
в S3, каталог пространств, обратные ссылки. Сервис — владелец `pg-docs` и бакета `s3://docs`.
Индексацией он **не** занимается: только публикует событие и отражает статус обработки.

Результат: админ загружает PDF, документ появляется в wiki, индексация идёт асинхронно,
а `status` переключается на `ready` по событию от ingest.

## Прочитать

- `ARCHITECTURE.md` §5 (каталог), §6.1 и §6.3 (потоки загрузки и обновления), §10, §11.
- Свой контракт целиком.

## API

| Метод | Путь | Примечание |
|---|---|---|
| POST | `/v1/uploads` | presigned PUT, 15 мин, max 50 МБ |
| GET/POST | `/v1/documents` | каталог и создание (admin) |
| GET/PATCH/DELETE | `/v1/documents/{id}` | PATCH требует `If-Match` |
| GET | `/v1/documents/{id}/content` | markdown + toc + anchors |
| GET/POST | `/v1/documents/{id}/versions` | список / новая версия |
| GET | `/v1/documents/{id}/versions/{no}` | метаданные версии |
| GET | `/v1/documents/{id}/status` | read-model по событиям ingest |
| GET | `/v1/documents/{id}/related`, `/backlinks` | wiki-навигация |
| POST | `/v1/documents:batchResolve` | заголовки для цитат чата |
| GET | `/v1/spaces` | пространства из scope |
| PUT | `/internal/v1/documents/{id}/versions/{no}/content` | **внутренний**, вызывается ingest |

Внутренний эндпоинт согласован лидом и в публичный контракт не входит: ingest передаёт
`{markdown, toc[], chunk_anchors[], page_count}` после парсинга, documents сохраняет и
возвращает 204. Идемпотентно по `(version_id, content_hash)`.

## Данные (БД `docs`)

```
documents(id, space_id, slug, title, doc_type, status, current_version_id,
          tags text[], acl text[], language, created_by, created_at, updated_at, published_at,
          deleted_at, UNIQUE(space_id, slug))
document_versions(id, document_id, version_no, sha256, mime, size_bytes, source_key,
          page_count, status, is_current, change_summary, created_by, created_at,
          parsed_md text, toc jsonb, anchors jsonb, content_hash,
          UNIQUE(document_id, version_no))
uploads(id, key, file_name, mime, size_bytes, sha256, created_by, expires_at, consumed_at)
doc_links(from_document_id, to_document_id, kind)
spaces(id PK, slug, title, doc_count int)             -- проекция из access
outbox(...), consumed_events(...)
```

Индексы: `documents(space_id, status)`, `documents(updated_at DESC)`,
`document_versions(document_id, is_current)`, GIN по `documents.tags`,
GIN `to_tsvector('russian', title)` для `?q=`.

## Логика

**Загрузка (двухшаговая):**
1. `POST /v1/uploads` → `upload_id`, presigned PUT c `Content-Type` и `Content-Length`.
   Ключ: `uploads/{upload_id}/{safe_name}`. Бакет `docs` сервис создаёт сам при старте,
   если его нет (в dev S3 — moto, в проде — MinIO/S3).
2. Клиент кладёт файл прямо в S3.
3. `POST /v1/documents` → проверка `HeadObject` (размер, MIME), потоковый sha256,
   дедуп: если `sha256` совпадает с текущей версией любого документа того же пространства
   → 409 `DUPLICATE_CONTENT` с `existing_document_id`. Иначе копирование в
   `docs/{doc_id}/{version_id}/{name}`, запись документа + версии v1 (`status=pending`),
   outbox-событие `documents.version.created.v1`, ответ 202.

**Версии:** новая версия создаётся с `is_current = false`; `is_current` переключается
**только** по `ingest.completed.v1` (в одной транзакции с `status=ready`). Пока идёт
индексация, читатели видят старую версию. `ingest.failed.v1` → `status=failed`,
документ виден только admin.

**Публикация:** обновление документа публикует `documents.metadata.updated.v1`
с `requires_reindex=true`, если изменились `space_id` или `acl`.

**Пространства (`GET /v1/spaces`)** — локальная проекция, а не вызов access на каждый
запрос. Заполняется событием `access.policy.changed.v1` (`space_created`/`space_deleted`).
Если документ создаётся в неизвестном пространстве — ленивое создание строки
(`slug = title = space_id`) и предупреждение в лог; корректное название придёт событием.
`doc_count` пересчитывается при изменении документов (триггер или инкремент в транзакции).

**Удаление:** soft-delete (`deleted_at`), `status=deleted`, событие с `purge_after`;
из выдачи исключается немедленно.

**batchResolve:** максимум 100 id; документы вне ACL-скоупа возвращаются как
`{document_id, accessible:false}` **без** названия (иначе утечка через чат).

**related:** v1 — локальная эвристика: общие теги, `doc_links`, то же пространство,
свежесть; без вызова retrieval (для этого нужны сервисные токены — этап 2).
`backlinks` — из `doc_links`.

**ETag** = `sha256(updated_at|current_version)`; `If-Match` не совпал → 412.

## Зависимости и моки

| Зависимость | Как обойтись |
|---|---|
| access (проверка act-токена) | локальная проверка подписи; `AUTH_DEV_MODE=true` + `X-Dev-User` |
| MinIO | `docker compose up minio`; в unit-тестах — `moto`/фейк-клиент за интерфейсом `ObjectStore` |
| ingest | в тестах публикуй события фикстурой в шину/NATS; e2e — после G2 |
| chat | не нужен |

## Критерии приёмки

1. Загрузка PDF: `uploads` → PUT → `POST /v1/documents` → 202, статус `pending`,
   в `outbox` одно событие с корректным `sha256`.
2. Повторная загрузка того же файла → 409 `DUPLICATE_CONTENT` с `existing_document_id`.
3. `ingest.completed.v1` переключает `is_current` и `status=ready`; при `ingest.failed.v1`
   — `status=failed`; повторная доставка события состояние не меняет.
4. `GET /content` возвращает markdown, `toc[]` с якорями и `chunks[]`; якорь из ответа
   существует в разметке (`id="chunk-..."`).
5. `batchResolve` по документу чужого пространства возвращает `accessible:false` без title.
6. `PATCH` без `If-Match` → 422, с устаревшим → 412, успешный — публикует
   `metadata.updated.v1` при смене `acl`/`space_id`.
7. `DELETE` → 202, документ исчезает из списка и по id даёт 410; событие в outbox.
8. `?limit=1000` → 422; `?cursor=` работает, страница не повторяет элементы.
9. `GET /v1/spaces` содержит пространство, созданное документом (ленивая проекция),
   а событие `access.policy.changed.v1` обновляет его `title` без дубля.

## Вне рамок

Парсинг файлов, чанкинг, эмбеддинги, рендер UI, OCR сканов, импорт из SharePoint.

## Вопросы лиду

Нет. Внутренний эндпоинт передачи контента и эвристика `related` согласованы.
