# Сервис: ingest

**Волна:** 2 · **Контракт:** [`contracts/openapi/ingest-service.yaml`](../../contracts/openapi/ingest-service.yaml)
**События:** потребляет `documents.version.created.v1`, `documents.deleted.v1`;
публикует `ingest.stage.changed.v1`, `ingest.completed.v1`, `ingest.failed.v1`
**Правила:** [`AGENTS.md`](../../AGENTS.md)

## Задача

Конвейер индексации: забрать файл → распарсить в markdown → порезать на структурные
чанки → получить эмбеддинги → записать в индекс `retrieval` → переключить алиас →
опубликовать результат. Плюс ручной reindex, ретраи и прогресс.

Результат: загрузка документа доводится до `ready` без участия человека, ошибка
обработки не ломает документ (он остаётся в статусе `failed`), повторный запуск
идемпотентен.

## Прочитать

- `ARCHITECTURE.md` §6.1 (загрузка), §6.3 (обновление), §12 (деградация).
- Свой контракт + `documents-service.yaml` (только внутренний `PUT .../content`).
- `retrieval-service.yaml` (только `/v1/index/**`), `models-service.yaml` (только `/v1/embeddings`).

## API

| Метод | Путь | Примечание |
|---|---|---|
| GET/POST | `/v1/jobs` | список / ручной запуск |
| GET | `/v1/jobs/{id}` | статус, стадии, прогресс |
| POST | `/v1/jobs/{id}:retry`, `:cancel` | |
| POST | `/v1/reindex` | `full` / `acl` / `embeddings` |
| GET | `/v1/stats` | очередь, DLQ, средние времена |

## Данные (БД `ingest`)

```
jobs(id, document_id, version_id, space_id, mode, status, priority,
     attempts, namespace, chunks_total, chunks_reused, error jsonb,
     created_at, started_at, finished_at, cancelled_at)
job_stages(job_id, name, status, started_at, finished_at, items_total, items_done, error)
dlq(id, job_id, payload jsonb, attempts, created_at)
outbox(...), consumed_events(event_id PK, consumed_at)
```

Индексы: `jobs(status, priority DESC, created_at)`, `jobs(document_id)`.

## Логика

**Пайплайн (стадии):** `fetch → parse → chunk → embed → write_index → swap → publish`.

1. **fetch** — `GetObject` из `s3://docs/{doc}/{ver}/...`, проверка размера.
2. **parse** — PDF: PyMuPDF4LLM (fallback: `pymupdf` + эвристика), DOCX: python-docx,
   MD/HTML: как есть. На выходе markdown с заголовками, нумерацией страниц и таблицами.
3. **chunk** — структурный: резать по H2/H3, целевой размер 500–800 токенов,
   overlap 12 %; каждый чанк: `ordinal`, `heading_path` (например
   `"Положение об отпусках > 4. Отпуск без сохранения ЗП"`), `page_from/page_to`,
   `char_start/char_end`, `anchor = "#chunk-" + chunk_id[:8]`, `content_hash`.
   Токены считать приближённо (`ceil(len(text)/4)`), модель токенизатора — в TODO не писать,
   зафиксировать формулу в README.
4. **embed** — `models /v1/embeddings` батчами по 32, семафор `EMBED_CONCURRENCY=2`;
   кэш models по `sha256(text)` даёт `reused_chunks`.
5. **write_index** — staging namespace `{space_id}-{generation}`; `batchUpsert` по 500.
6. **swap** — `POST /v1/index/namespaces/{ns}:swap` c `alias=space-{space_id}`.
7. **publish** — `ingest.completed.v1` (или `failed`) в outbox + `PUT` контента в documents.

**Обновление версии:** инкрементальность обеспечивается кэшем эмбеддингов, а не diff'ом;
`namespace` создаётся новый (generation = timestamp), чтобы swap был атомарным.
Не меняй `is_current` — это делает `documents` по событию.

**Прогресс:** `ingest.stage.changed.v1` не чаще, чем на каждые 5 % и не чаще 1 раза в 2 с.

**Надёжность:**
- каждый шаг идемпотентен; `:retry` продолжает с упавшей стадии, а не с нуля;
- 5 попыток с backoff, затем `dlq` + `ingest.failed.v1`;
- `:cancel` — кооперативно между стадиями (флаг в Redis), после cancel публикуется `failed`
  с `code=CANCELLED`;
- `documents.deleted.v1` — отменить активные задания и вызвать `chunks:delete`.

**Приоритет:** обновления (`mode=update`) — priority 3, bulk reindex — 8; воркер берёт
меньшее число первым.

## Зависимости и моки

| Зависимость | Как обойтись |
|---|---|
| documents | контракт заморожен (волна 1); для unit-тестов — фейк-клиент |
| retrieval | `/v1/index/**`; для unit — фейк, для интеграции — compose |
| models | `tools/mocks/models_mock.py` (порт 8090) |
| S3 | MinIO из compose; в unit — `ObjectStore`-фейк |

## Критерии приёмки

1. PDF на 100 страниц: 7 стадий, `progress` доходит до 100, событие `completed` ровно одно.
2. Чанки: `heading_path` заполнен, размер в диапазоне 400–900 токенов, `anchor` уникален,
   `char_start/char_end` монотонны.
3. Повторный запуск того же `version_id` не создаёт дублей в индексе (idempotent upsert),
   `chunks_reused > 0` благодаря кэшу эмбеддингов.
4. Ошибка парсинга → `failed` с `code=PARSE_FAILED`, документ не становится `ready`,
   задание попадает в DLQ после 5 попыток.
5. `:retry` после устранения причины продолжает с `parse`, а не с `fetch` (проверить по stages).
6. `:cancel` переводит задание в `failed/CANCELLED`, индекс не меняется.
7. `documents.deleted.v1` удаляет чанки документа из всех namespace.
8. `reindex mode=acl` не вызывает эмбеддинги (проверить счётчиком вызовов мока).

## Вне рамок

OCR сканов, извлечение картинок, определение языка моделью, дедупликация документов
(это делает documents).

## Вопросы лиду

Нет. Формула подсчёта токенов и отсутствие diff'а согласованы (кэш эмбеддингов дешевле).
