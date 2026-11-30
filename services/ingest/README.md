# Ingest

Локальный pipeline индексации. HTTP слушает порт **8085**.

## Запуск

Из `services/ingest` (Python 3.12):

```powershell
..\..\.venv\Scripts\python -m pip install --keyring-provider disabled -e '.[dev]'
..\..\.venv\Scripts\python -m alembic upgrade head
..\..\.venv\Scripts\python -m uvicorn app.main:app --port 8085
```

Повторный `alembic upgrade head` ничего не меняет. Dockerfile выполняет миграции перед запуском.

## Переменные окружения

Все значения ниже предназначены только для dev. `AUTH_DEV_MODE` по умолчанию false.

| Переменная | Dev-значение / назначение |
|---|---|
| DATABASE_URL | postgresql+asyncpg://consultant:consultant@localhost:5432/ingest |
| REDIS_URL | redis://localhost:6379/5 |
| NATS_URL / NATS_STREAM | nats://localhost:4222 / CONSULTANT |
| S3_ENDPOINT_URL | http://localhost:9000 |
| S3_ACCESS_KEY / S3_SECRET_KEY / S3_BUCKET | test / test / docs |
| S3_REGION | us-east-1 |
| DOCUMENTS_URL | http://localhost:8082 |
| MODELS_URL | http://localhost:8090 |
| RETRIEVAL_URL | http://localhost:8084 |
| EMBEDDING_MODEL / EMBED_CONCURRENCY | bge-m3 / 2 |
| MAX_FILE_BYTES | 104857600 |
| AUTH_DEV_MODE | false; dev-заголовки принимаются только при true |
| ACT_KEYS | JSON-объект kid → публичный PEM-ключ |
| ACT_ISSUER / ACT_AUDIENCE | access / ingest |
| DOCUMENTS_TOKEN / RETRIEVAL_TOKEN / MODELS_TOKEN | сервисные act-токены с соответствующими aud |
| EVENTS_ENABLED | true; false для изолированных API-тестов |
| ENV / LOG_LEVEL | dev / INFO |

При `ENV!=dev` dev-аутентификация и стандартные секреты запрещены.
Потребители durable создаются в существующем стриме CONSULTANT. Стрим сервис не меняет.

## Использование

```sh
curl -H 'X-Dev-User: lead:admin:hr' http://localhost:8085/v1/jobs
curl -X POST http://localhost:8085/v1/jobs -H 'X-Dev-User: lead:admin:hr' -H 'Idempotency-Key: 9905e68b-0000-4000-8000-000000000001' -H 'Content-Type: application/json' -d '{"document_id":"doc1","version_id":"v1","mode":"reindex"}'
curl -X POST -H 'X-Dev-User: lead:admin:hr' http://localhost:8085/v1/jobs/JOB_ID:retry
curl -X POST -H 'X-Dev-User: lead:admin:hr' http://localhost:8085/v1/jobs/JOB_ID:cancel
curl -X POST http://localhost:8085/v1/reindex -H 'X-Dev-User: lead:admin:hr' -H 'Idempotency-Key: 9905e68b-0000-4000-8000-000000000002' -H 'Content-Type: application/json' -d '{"mode":"acl","space_id":"hr"}'
```

Во всех административных запросах нужны роль admin и space в scope токена, включая списки, прямые ID и статистику.

## Обработка

Стадии: fetch → parse → chunk → embed → write_index → swap → publish.
Исходные байты, markdown, чанки и векторы сохраняются как ingest-owned checkpoints в собственной БД.
Retry сохраняет done-стадии; повторно выполняется упавшая стадия. После 5 попыток — DLQ и failed.
Ошибка парсинга имеет код PARSE_FAILED; completion и swap не выполняются. OCR вне рамок.

PDF: pymupdf, эвристика размеров шрифтов, таблицы и маркеры страниц. DOCX: python-docx, заголовки и таблицы.
MD/HTML сохраняются как есть. Чанкинг использует H2/H3, объединяет короткие секции, целевой размер 500–800 токенов.
Оценка токенов: `ceil(len(text)/4)`. Перекрытие длинных секций: 336 символов (~12% от 2800).
Короткие документы и секции на краю могут быть меньше целевого размера.
ID чанка — SHA256(document_id, version_id, ordinal, content_hash); anchor = #chunk- + первые 8 символов ID.
Embeddings: батчи до 32, общий семафор EMBED_CONCURRENCY; cached из models суммируется в chunks_reused.

Namespace: `{space_id}-{UTC timestamp с микросекундами}`. Для retry он остаётся прежним.
Новая генерация включает ранее успешно обработанные документы пространства из checkpoints; заменяется версия целевого документа.
Сборка, swap и удаление сериализованы PostgreSQL advisory lock, освобождаемым при завершении процесса.
Upsert: до 500 чанков и менее 8 МБ. Alias: `space-{space_id}`.
Контент передаётся `PUT /internal/v1/documents/{id}/versions/{version_no}/content`:
`{markdown, toc, chunk_anchors, page_count}`. При dev передаётся `X-Dev-Service: ingest`.
Контент сохраняется перед swap и повторно на publish. Только documents переключает is_current.
В событиях — метаданные, без markdown, текстов и векторов. Все события публикуются через transactional outbox.

Cancel: Redis-флаг + долговечный cancelled_at; проверяется между стадиями. До swap результат failed/CANCELLED.
После начала финального swap отмена получает 409: видимый индекс уже может быть переключён.
Удаление документа сериализовано с pipeline, отменяет задания, сохраняет tombstone и удаляет чанки во всех namespace пространства.
ACL reindex вызывает только retrieval reindex-hint, без embeddings, swap и completed (версия документа не меняется).

## Проверки и ограничения

`/healthz`, `/readyz` (БД, Redis, NATS и фоновые задачи), `/metrics`; JSON-логи включают trace_id.
Тесты: `python -m pytest tests` из сервиса; требуется установленное dev-окружение.
Для интеграционных тестов задайте `INGEST_TEST_DATABASE_URL` (БД `ingest` или `ingest_test`):
фикстуры создают отдельную случайную схему и удаляют только её. Без переменной интеграционные тесты пропускаются.

Ручной запуск и bulk reindex используют версии из уже принятых source events: API получения произвольной исходной версии
не входит в разрешённую область контрактов. Неизвестная версия возвращает VERSION_NOT_FOUND.
Восстановление полной генерации требует сохранённых ingest checkpoints для всех документов; существующий внешний индекс не импортируется.
Очередь реализована в PostgreSQL, Redis хранит отмену. Один pipeline worker выполняет задания, batches embeddings параллельны.
Срок хранения checkpoints пока не ограничен: они нужны для восстановления и сборки полных генераций.
