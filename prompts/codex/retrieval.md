Ты реализуешь сервис `retrieval` (волна 2) в репозитории `consultant`. Текущий каталог — worktree `feat/retrieval`.

## Прочитай (только это)

1. `AGENTS.md` — правила, стек, DoD.
2. `docs/briefs/04-retrieval.md` — твоё ТЗ (инварианты ACL и swap обязательны).
3. `contracts/openapi/retrieval-service.yaml` — контракт, менять нельзя.
4. `ARCHITECTURE.md` — §5, §6.3, §7.3, §10, §12.
5. `contracts/examples/search-hybrid.json` — формат ответа.
6. Для образца стиля: `services/documents/` (волна 1, принята).

## Задача

Гибридный поиск: vector (pgvector) + lexical (tsvector), RRF, cross-encoder rerank через
`models`, ACL-фильтр **внутри SQL**, namespace/alias для атомарной публикации.

Стартовая точка — `services/_template/`. БД `index` уже существует и содержит расширения
`vector` и `pg_trgm`.

## Обязательно

- Все эндпоинты контракта: `/v1/search`, `/v1/playground`, `/v1/index/namespaces*`,
  `chunks:batchUpsert`, `chunks:delete`, `:swap`, `/v1/index/reindex-hint`, health/metrics.
- **`operationId` на каждом маршруте ровно как в контракте** (это проверяется автоматически).
- ACL: `space_id = ANY($spaces) AND (cardinality(acl)=0 OR acl && $principal)`
  в **обоих** запросах (vector и lexical). Фильтрация после выборки запрещена.
- `space_ids` в запросе только сужают scope из act-токена.
- RRF (k=60), dedupe по `chunk_id`, расширение соседями ±1, лимит чанков на документ.
- Rerank через `models /v1/rerank`; при ошибке — вернуть fused-порядок (деградация, не 500).
- `batchUpsert` идемпотентен по `chunk_id`; `:swap` — одна транзакция над `aliases`.
- Кэш поиска в Redis (TTL 5 мин, ключ = хэш запроса и scope), только при `cache=true`.
- `X-Timeout-Ms` → 503 `DEADLINE_EXCEEDED`, если не успел.
- Dockerfile: `EXPOSE 8084`, приложение слушает **8084** (порт контракта).
- Свои unit/integration тесты в `services/retrieval/tests/`.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/index`
- `MODELS_URL=http://localhost:8090` (мок моделей уже работает)
- `REDIS_URL=redis://localhost:6379/0`, `NATS_URL=nats://localhost:4222`
- `AUTH_DEV_MODE=true`, `ACT_KEYS` выдаёт харнесс.

## Проверка

Запускать сервис и тесты не требуется: Python-инструменты в песочнице падают (DLL/ssl),
приёмку прогоняет лид. Сверься сам:

- все `operationId` присутствуют, лишних эндпоинтов нет;
- в SQL-запросах есть фильтр по spaces и acl;
- `rank` начинается с 1 и уникален; `timings.total_ms` заполнен;
- swap не оставляет «полупустой» индекс.

## Границы

- Не менять `deploy/**`, `contracts/**`, `tests/acceptance/**`, `docs/**`, `ARCHITECTURE.md`.
- Не менять другие сервисы.
- Не реализовывать парсинг и эмбеддинги — только вызовы `models`.

## Отчёт

План 10–15 строк перед кодом; в конце — отчёт по `AGENTS.md` §10 и явно: сколько
эндпоинтов, где ACL-фильтр, как реализован swap.
