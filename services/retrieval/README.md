# Retrieval service

Гибридный поиск в собственной БД `index`: pgvector cosine + русский полнотекстовый
поиск и pg_trgm, RRF (k=60), rerank через локальный models-service.

## Запуск

Команды выполняются из корня репозитория. Инфраструктура должна быть доступна заранее.
Изменения compose этому сервису не требуются.

```powershell
.venv\Scripts\python.exe -m pip install --keyring-provider disabled -e 'services/retrieval[dev]'
$env:DATABASE_URL = 'postgresql+asyncpg://consultant:consultant@localhost:5432/index'
$env:AUTH_DEV_MODE = 'true'
$env:MODELS_URL = 'http://localhost:8090'
$env:REDIS_URL = 'redis://localhost:6379/0'
$env:NATS_URL = 'nats://localhost:4222'
.venv\Scripts\python.exe -m alembic -c services/retrieval/alembic.ini upgrade head
Set-Location services/retrieval
..\..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8084
```

Контейнер: `docker build -t consultant-retrieval services/retrieval`.
Миграции выполняются отдельным шагом перед запуском: `alembic upgrade head`.
Повторный `upgrade head` ничего не меняет.

## Настройки

Все настройки читаются из env, файл .env автоматически не загружается.
Секреты и production credentials передаются исключительно через окружение.

| Переменная | Dev-значение / назначение |
|---|---|
| DATABASE_URL | postgresql+asyncpg://consultant:consultant@localhost:5432/index |
| MODELS_URL | http://localhost:8090 |
| REDIS_URL | redis://localhost:6379/0 |
| NATS_URL | nats://localhost:4222 |
| NATS_STREAM | CONSULTANT; stream должен быть создан инфраструктурой |
| EVENTS_ENABLED | true; false для изолированных тестов без NATS |
| AUTH_DEV_MODE | false; включать только в dev |
| ACT_KEYS | JSON-объект kid → публичный PEM |
| ACT_AUDIENCE / ACT_ISSUER | retrieval / access |
| EMBEDDING_MODEL | bge-m3 |
| RERANK_MODEL | bge-reranker-v2-m3 |
| HNSW_EF_SEARCH | 64 |
| LEXICAL_FALLBACK | true |
| CLEANUP_INTERVAL_SECONDS | 30 |
| ENV / LOG_LEVEL | dev / INFO |

В production `ENV` должен отличаться от dev. Dev credentials и dev authentication
при этом отклоняются. JWT допускает только EdDSA/RS256, проверяет aud, iss, exp, iat,
sub и типы claims. Режим разработки использует `X-Dev-User: id:roles:spaces`.

## API и примеры

Реализованы **12 операций контракта**, включая healthz и readyz.
`GET /metrics` — дополнительный технический маршрут без публикации в OpenAPI.
Swagger/redoc/openapi HTTP-маршруты отключены. operationId совпадают с контрактом.

Поиск разрешён аутентифицированным пользователям в их scope.
Playground требует admin. Мутации индекса требуют admin, ingest/indexer либо
подписанный service principal; scope пространств проверяется и для них.
Namespace вне scope скрывается как 404; ACL внутри пространства не обходится ролью admin.

```bash
curl -X POST http://localhost:8084/v1/index/namespaces \
  -H 'X-Dev-User: admin:admin:hr' -H 'Content-Type: application/json' \
  -d '{"space_id":"hr","generation":"20261130T120000Z"}'

curl -X POST http://localhost:8084/v1/index/namespaces/hr-20261130T120000Z/chunks:batchUpsert \
  -H 'X-Dev-User: admin:admin:hr' -H 'Content-Type: application/json' \
  -d '{"embedding_model":"bge-m3","chunks":[{"chunk_id":"chunk-one","document_id":"doc-one","version_id":"v1","space_id":"hr","ordinal":0,"heading_path":"Отпуск","text":"Отпуск предоставляется по заявлению.","anchor":"#chunk-one","content_hash":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}]}'

curl -X POST http://localhost:8084/v1/index/namespaces/hr-20261130T120000Z:swap \
  -H 'X-Dev-User: admin:admin:hr' -H 'Content-Type: application/json' \
  -d '{"alias":"space-hr","retain_previous_minutes":10}'

curl -X POST http://localhost:8084/v1/search \
  -H 'X-Dev-User: reader:employee:hr' -H 'X-Timeout-Ms: 600' \
  -H 'Content-Type: application/json' \
  -d '{"query":"отпуск","space_ids":["hr"],"mode":"hybrid","cache":false}'

curl -X POST http://localhost:8084/v1/playground \
  -H 'X-Dev-User: admin:admin:hr' -H 'Content-Type: application/json' \
  -d '{"query":"отпуск","rerank":{"top_n":100},"cache":false}'

curl http://localhost:8084/healthz
curl http://localhost:8084/readyz
curl http://localhost:8084/metrics
```

При отсутствии embedding в batch сервис вызывает models; парсинга и вычисления
эмбеддингов в retrieval нет. Явно переданный вектор может иметь 256–4096 компонент.
Для размерности 1024 используется частичный HNSW-индекс; остальные размерности
хранятся без потерь и ищутся точным cosine search. Модель поиска выбирается через env.
Нулевой вектор отклоняется (cosine не определён).

## Инварианты

* `app/db/repository.py:ACL` включён в vector, lexical и neighbor SQL до LIMIT:
  `c.space_id = ANY(:spaces) AND NOT c.is_deleted AND
  (cardinality(c.acl)=0 OR c.acl && :principal)`.
  Principal включает subject, roles и groups. `space_ids` только пересекает scope.
* Search экспортирует REPEATABLE READ snapshot; параллельные SQL-ветки импортируют его,
  соседи читаются в исходной транзакции. Даже немедленная очистка старого namespace
  не меняет снимок уже выполняющегося запроса.
* Swap изменяет aliases, active/retired и retire_at одной транзакцией. Общая строка
  index_state сериализует записи, включая первое создание alias и фоновые удаления.
  Текущий namespace не удаляется. Предыдущий при первом swap обозначается пустой строкой.
* chunk_id глобально уникален; повторный upsert обновляет запись. Перенос chunk_id
  в другой namespace запрещён с 422. Для нового staging нужны новые chunk_id.
* Rerank получает top_n ≤ 100 (default 30). Отключение или ошибка сохраняют fused-порядок;
  деградация обозначается timings.degraded и счётчиком retrieval_degraded_mode_total.
  При недоступности embeddings включается lexical fallback, если разрешён env.
* После rerank/threshold выбираются seed-чанки, добавляются соседи той же версии;
  дедупликация, лимит на документ и top_k применяются к итоговой выдаче.
  Ранги результата и каждой playground-стадии начинаются с 1.
* Redis SET EX 300 используется только при cache=true и непустом результате.
  Ключ включает все параметры, эффективный scope, principal и ревизию индекса.
  Любая мутация данных/ACL меняет ревизию в своей транзакции; старые ключи истекают сами.
  Недоступность Redis означает промах кэша.
* X-Timeout-Ms охватывает очередь поиска, модели, SQL, кэш и сериализацию ответа.
  Бюджет 1 мс недостаточен для обработки и возвращает 503 DEADLINE_EXCEEDED.
  Частичный ответ при дедлайне не возвращается.
* События documents.metadata.updated.v1 и documents.deleted.v1 обрабатываются
  транзакционно с consumed_events. Повторы не меняют состояние. После пяти попыток
  с backoff событие сохраняется в dead_letters, увеличивается метрика, delivery завершается.
  Delete оставляет document tombstone, предотвращающий воскрешение при replay upsert.
* doc_type/language/updated_at для фильтров проецируются из metadata.updated событий;
  space_id/acl также обновляются через reindex-hint. Никаких запросов к чужой БД нет.

## Тесты

Из корня репозитория:

```powershell
$env:TEST_DATABASE_URL = 'postgresql+asyncpg://consultant:consultant@localhost:5432/index'
.venv\Scripts\python.exe -m pytest services/retrieval/tests --cov=app --cov-report=term-missing
```

Фикстуры создают отдельную случайную схему только в БД index/index_test, применяют
миграцию дважды и удаляют свою схему после теста. Нужен PostgreSQL с vector/pg_trgm.
Без TEST_DATABASE_URL интеграционные тесты пропускаются; unit/API auth/contract
проверки выполняются без инфраструктуры. Модели и Redis подменяются локальными fake.
Проверяются JSON Schema ответов, operationId, ACL всех веток, swap с 20 поисками,
MVCC при удалении старой версии, идемпотентность, события, дедлайн и деградация.

## Ограничения проверки

По заданию сервис, Python-тесты и Docker здесь не запускались: выполнение и измерение
покрытия/латентности выполняет лид. Статическая сверка не подтверждает бюджет 400 мс.
Начальные doc_type/language отсутствуют в ChunkInput: фильтр по неизвестному
метаданному не возвращает документ до получения metadata.updated проекции.
Отдельного HTTP-запроса за этими полями в documents нет.
