Ты реализуешь сервис `ingest` (волна 2) в репозитории `consultant`. Текущий каталог — worktree `feat/ingest`.

## Прочитай (только это)

1. `AGENTS.md`.
2. `docs/briefs/05-ingest.md` — твоё ТЗ.
3. `contracts/openapi/ingest-service.yaml` — контракт, менять нельзя.
4. `ARCHITECTURE.md` — §5, §6.1, §6.3, §12.
5. `contracts/schemas/documents.version.created.v1.json`, `ingest.completed.v1.json`,
   `ingest.failed.v1.json`, `ingest.stage.changed.v1.json`.
6. Для образца: `services/documents/` (волна 1, принята), особенно `app/events/worker.py`.

## Задача

Конвейер индексации: событие `documents.version.created.v1` → скачать файл → распарсить
в markdown → нарезать структурные чанки → эмбеддинги через `models` → записать в индекс
`retrieval` → переключить alias → опубликовать `ingest.completed.v1`.

## Обязательно

- Все эндпоинты контракта: `/v1/jobs`, `/v1/jobs/{id}`, `:retry`, `:cancel`, `/v1/reindex`,
  `/v1/stats`, health/metrics. **`operationId` ровно как в контракте.**
- Потребление `documents.version.created.v1` и `documents.deleted.v1` из стрима
  `CONSULTANT` (durable consumer, дедуп по `event_id`).
- Стадии `fetch → parse → chunk → embed → write_index → swap → publish`; прогресс
  `ingest.stage.changed.v1` не чаще 1 раза в 2 с и не чаще каждых 5 %.
- Парсинг: PDF (PyMuPDF4LLM или pymupdf), DOCX (python-docx), MD/HTML — как есть.
- Чанкинг: по H2/H3, 500–800 токенов, overlap ~12 %, поля `ordinal`, `heading_path`,
  `page_from/page_to`, `char_start/char_end`, `anchor = "#chunk-" + id[:8]`.
- **Передача контента в `documents`:** `PUT /internal/v1/documents/{id}/versions/{no}/content`
  с `{markdown, toc[], chunk_anchors[], page_count}`. Внутренний эндпоинт требует
  сервисную идентичность: заголовок `X-Dev-Service: ingest` при `AUTH_DEV_MODE=true`
  (documents будет это принимать) — отправляй его.
- Эмбеддинги батчами ≤ 32, семафор `EMBED_CONCURRENCY=2`.
- Запись индекса: staging namespace `{space_id}-{generation}` → `chunks:batchUpsert`
  → `POST /v1/index/namespaces/{ns}:swap` с `alias=space-{space_id}`.
- `:retry` продолжает с упавшей стадии; `:cancel` кооперативно между стадиями;
  5 попыток с backoff → DLQ + `ingest.failed.v1`.
- `reindex mode=acl` не вызывает эмбеддинги.
- Dockerfile: `EXPOSE 8085`, слушать **8085**.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/ingest`
- `S3_ENDPOINT_URL=http://localhost:9000`, `S3_ACCESS_KEY=test`, `S3_SECRET_KEY=test`,
  `S3_BUCKET=docs`
- `MODELS_URL=http://localhost:8090`, `RETRIEVAL_URL=http://localhost:8084`,
  `DOCUMENTS_URL=http://localhost:8082`
- `NATS_URL=nats://localhost:4222`, `NATS_STREAM=CONSULTANT`
- `AUTH_DEV_MODE=true`

## Проверка

Запускать тесты не требуется (их прогонит лид). Сверься сам: все `operationId` на месте;
стадии и прогресс соответствуют брифу; повторный запуск не создаёт дублей в индексе;
в событиях нет markdown (только метаданные).

## Границы

- Не менять `deploy/**`, `contracts/**`, `tests/acceptance/**`, `docs/**`, `ARCHITECTURE.md`.
- Не менять `documents`/`retrieval`/`models` — только вызывать по контракту.
- Никаких внешних API.

## Отчёт

План 10–15 строк, затем код; в конце — отчёт по `AGENTS.md` §10 и явно: как передаёшь
контент, как строится namespace, что происходит при ошибке парсинга.
