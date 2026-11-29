# Сервис: retrieval

**Волна:** 2 · **Контракт:** [`contracts/openapi/retrieval-service.yaml`](../../contracts/openapi/retrieval-service.yaml)
**Правила:** [`AGENTS.md`](../../AGENTS.md)

## Задача

Поиск по индексу: гибрид (vector + lexical), RRF-слияние, cross-encoder rerank,
ACL-фильтр **внутри** SQL-запроса и управление namespace/alias для атомарной публикации
новых версий документов.

Результат: `chat` получает релевантные фрагменты с якорями за ≤ 400 мс, `ingest` умеет
писать индекс и переключать алиас без простоя, чужое пространство не протекает.

Это самый сложный сервис проекта. Если сомневаешься — упрощай, но не нарушай инварианты
ACL и атомарности.

## Прочитать

- `ARCHITECTURE.md` §5, §6.3, §7.3, §10, §12.
- Свой контракт целиком + `contracts/examples/search-hybrid.json`.

## API

| Метод | Путь | Примечание |
|---|---|---|
| POST | `/v1/search` | основной; читает alias, не конкретный namespace |
| POST | `/v1/playground` | admin, полная трассировка этапов |
| GET/POST | `/v1/index/namespaces` | список / создание staging |
| POST | `/v1/index/namespaces/{ns}/chunks:batchUpsert` | ≤ 500 чанков, идемпотентно по `chunk_id` |
| POST | `/v1/index/namespaces/{ns}/chunks:delete` | по `document_id` / `version_id` |
| POST | `/v1/index/namespaces/{ns}:swap` | атомарное переключение alias |
| DELETE | `/v1/index/namespaces/{ns}` | только неактивный |
| GET | `/v1/index/namespaces/{ns}/stats` | |
| POST | `/v1/index/reindex-hint` | пересчёт ACL-полей чанков |

## Данные (БД `index`, расширение pgvector)

```
namespaces(id, name unique, space_id, status[building|active|retired], created_at)
aliases(alias PK, namespace_id, updated_at)          -- alias = 'space-<space_id>'
chunks(id PK, namespace_id, document_id, version_id, space_id, acl text[],
       ordinal, heading_path, text, token_count, anchor,
       page_from, page_to, char_start, char_end, content_hash, is_deleted bool,
       tsv tsvector GENERATED ALWAYS AS (to_tsvector('russian', text)) STORED)
embeddings(chunk_id PK, model text, dim int, vector vector(1024))
```

Индексы: `embeddings` — HNSW `vector_cosine_ops (m=16, ef_construction=64)`;
`chunks` — GIN(tsv), btree `(namespace_id, document_id)`, GIN(acl);
`chunk_terms` не нужен — используй `tsv` и `pg_trgm` для коротких запросов.

Параметры запроса: `SET LOCAL hnsw.ef_search = 64` (настраиваемо через env).

## Логика

**Поиск:**
1. Взять `spaces` из act-токена; `request.space_ids` — **пересечение**, не объединение.
   Если пересечение пусто → 200 с `results: []` и `acl_scope: []` (не 403).
2. Для каждого пространства разрешить alias → активный namespace.
3. Параллельно: vector top-`vector_candidates` и lexical top-`lexical_candidates`.
   В **обоих** запросах обязательное условие:
   `c.space_id = ANY($spaces) AND c.is_deleted = false
    AND (cardinality(c.acl) = 0 OR c.acl && $principal)`.
4. RRF: `score = Σ 1/(60 + rank_i)`, дедуп по `chunk_id`.
5. Rerank через `models /v1/rerank` (top 30) → фильтр по `threshold` → top_k.
   При `rerank.enabled=false` или ошибке models — вернуть fused-порядок и `degraded`
   в таймингах (не падать).
6. Расширение соседями `ordinal ± 1` в пределах той же `version_id`, затем
   `max_chunks_per_document` (по умолчанию 3), пересчёт `rank` с 1.
7. Кэш Redis: ключ = `sha256(query|spaces|filters|top_k|mode|rerank)`, TTL 5 мин,
   только при `cache=true` и непустом результате.

**Индекс:**
- `batchUpsert` — `INSERT ... ON CONFLICT (chunk_id) DO UPDATE`; `namespace_id`
  в запросе не меняется; чанки другого namespace отклоняются (422).
- `swap` — одна транзакция: `UPDATE aliases SET namespace_id=...`; предыдущий namespace
  получает `status=retired` и `retire_at=now()+retain_previous_minutes`; фоновая задача
  удаляет по TTL. Читатель в момент swap видит либо старый, либо новый набор (тест с
  двумя параллельными сессиями).
- `chunks:delete` — soft-delete (`is_deleted=true`) сразу, физическое удаление фоном.
- `reindex-hint` — обновить `space_id`/`acl` у всех чанков документа.

**Таймаут:** из `X-Timeout-Ms`; не успел — 503 `DEADLINE_EXCEEDED`, а не «половина».

## Зависимости и моки

| Зависимость | Как обойтись |
|---|---|
| models (embeddings/rerank) | `tools/mocks/models_mock.py` (порт 8090) — детерминированные векторы |
| ingest | не нужен: наполняй индекс фикстурами в тестах |
| access | проверка подписи act-токена локально; `AUTH_DEV_MODE=true` для тестов |

## Критерии приёмки

1. Вектор + лексика: запрос с точным термином из документа находит его даже при
   низком vector-score (проверить, что lexical-ветка реально работает).
2. **ACL-утечка:** чанк пространства, отсутствующего в токене, не возвращается ни при
   `space_ids` с чужим id, ни без него; тест на 3 комбинациях.
3. Повторный `batchUpsert` того же `chunk_id` не создаёт дубль; `deleted` чанк
   не возвращается в поиске.
4. Swap: 20 параллельных поисков во время переключения не возвращают пустой результат.
5. `rerank.threshold` отсекает нерелевантное; при `enabled=false` порядок — fused.
6. `max_chunks_per_document=3` соблюдается, `rank` уникален.
7. `X-Timeout-Ms: 1` → 503 `DEADLINE_EXCEEDED`.
8. Playground возвращает 4 стадии (`vector`, `lexical`, `fused`, `reranked`).

## Вне рамок

Парсинг, эмбеддинги (только вызов models), управление документами, UI.

## Вопросы лиду

Нет. Семантика ACL и swap зафиксирована; менять — только через `CONTRACT CHANGE REQUEST`.
