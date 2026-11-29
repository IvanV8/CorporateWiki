# Архитектура: корпоративный консультант с локальной LLM, RAG и wiki-библиотекой

**Версия:** 1.0 · **Статус:** предложение к ревью · **Связанный документ:** [prompt_corporate_rag_wiki.md](<prompt_corporate_rag_wiki.md>)

Документ описывает верхнеуровневую архитектуру (C4 L1–L2): состав независимых сервисов,
их границы ответственности и владение данными, контракты взаимодействия (синхронные REST/SSE
и асинхронные события), сквозные механизмы (аутентификация, ACL, консистентность, наблюдаемость)
и модель масштабирования. Машиночитаемые контракты лежат в [`contracts/`](contracts/CONVENTIONS.md).

---

## 1. Назначение и рамки

Система отвечает на вопросы сотрудников по корпоративной библиотеке документов, показывая
источники, и публикует саму библиотеку в виде wiki. Администратор загружает и обновляет
документы; изменения попадают в поиск без простоя. Всё исполняется on-premise: LLM, эмбеддинги
и rerank — локальные модели.

**Архитектурная цель:** каждый функциональный модуль — независимо развёртываемый сервис со
своей БД, своим контрактом и своей моделью масштабирования. Интеграция — только через
опубликованные контракты, без общих таблиц и без распределённых транзакций.

**Вне рамок этого документа:** дизайн UI-экранов (см. ТЗ), выбор конкретной LLM, юридические
аспекты хранения ПДн, детальный capacity planning по GPU.

---

## 2. Принципы декомпозиции

| # | Принцип | Как проверяется |
|---|---|---|
| P1 | **Одна причина изменения на сервис.** Границы — по бизнес-возможностям (документы, поиск, диалог, доступ, модели, аудит), не по слоям. | Сервис нельзя описать словами «и ещё немного…» |
| P2 | **Своя БД.** Ни один сервис не читает схему другого; обмен — API или события. | `grep` по DSN: один сервис — один набор креденшелов |
| P3 | **Контракт раньше кода.** OpenAPI/AsyncAPI коммитятся, из них генерируются клиенты. | CI падает при расхождении спеки и реализации |
| P4 | **Синхронно — только то, что нужно для ответа пользователю.** Всё остальное — события. | Цепочка sync-вызовов ≤ 3 переходов |
| P5 | **Слабая связанность по времени.** Падение вторичного сервиса не блокирует основной поток. | Матрица деградации (§12) |
| P6 | **Идемпотентность по умолчанию.** Повторы безопасны: `Idempotency-Key`, outbox, дедуп по хэшу. | Тесты на повторную доставку |
| P7 | **ACL — в момент поиска, а не после.** Права проверяются фильтром в запросе к индексу. | e2e «чужое пространство не протекает» |
| P8 | **Версионирование всего.** API `v1`, события `.v1`, документы — версии, промты — версии. | Схема реестра контрактов |

---

## 3. Контекст системы (C4 L1)

```mermaid
flowchart LR
    U[Сотрудник] -->|браузер| WEB[Web-приложение]
    A[Администратор] -->|браузер| WEB
    WEB --> SYS[Консультант: чат + wiki + RAG]
    SYS -->|OIDC| IDP[Корпоративный IdP<br/>Keycloak / AD FS]
    SYS -->|только чтение| SRC[(Файловые шары,<br/>Confluence/SharePoint —<br/>опционально, этап 2)]
    SYS -->|метрики, логи, трейсы| OBS[Grafana / Prometheus / Loki]
    SYS -.->|нет трафика| NET((Внешние LLM API<br/>запрещены))
```

Внешние зависимости: IdP (обязательно), S3-совместимое хранилище (обязательно),
GPU-инфраструктура для моделей (обязательно). Внешние LLM/embedding-сервисы — запрещены
политикой и проверяются тестом.

---

## 4. Контейнеры (C4 L2)

```mermaid
flowchart TB
    WEB["Web (Next.js)<br/>wiki, chat, admin"]

    GW["gateway :8080<br/>BFF: OIDC, act-токены<br/>rate limit, SSE"]

    subgraph core["Доменные сервисы (stateless, HPA)"]
        ACC["access :8081<br/>RBAC, ACL, act-токены"]
        DOC["documents :8082<br/>документы, версии, wiki"]
        CHAT["chat :8083<br/>сессии, оркестрация RAG"]
        RET["retrieval :8084<br/>гибридный поиск, rerank"]
        ING["ingest :8085<br/>парсинг, чанкинг, индексация"]
        MOD["models :8086<br/>шлюз к LLM/эмбеддингам/rerank"]
        AUD["audit :8087<br/>журнал действий"]
    end

    subgraph data["Хранилища (по владельцу)"]
        PG1[(pg-access)]
        PG2[(pg-docs)]
        PG3[(pg-chat)]
        PG4[(pg-index<br/>pgvector)]
        PG5[(pg-ingest)]
        PG6[(pg-audit)]
        S3[(MinIO / S3<br/>оригиналы)]
        RDS[(Redis<br/>кэш, лимиты, SSE fanout)]
        BUS{{NATS JetStream<br/>шина событий}}
    end

    subgraph gpu["GPU-пул"]
        VLLM[vLLM / Ollama<br/>chat-модель]
        TEI_E[TEI: bge-m3<br/>эмбеддинги]
        TEI_R[TEI: bge-reranker<br/>cross-encoder]
    end

    WEB -->|HTTPS| GW
    GW --> ACC
    GW --> DOC
    GW --> CHAT
    GW --> ING
    GW --> AUD

    CHAT -->|sync, 400 ms| RET
    CHAT -->|sync, stream| MOD
    RET -->|sync, 100–150 ms| MOD
    ING -->|sync batch| MOD
    DOC -->|sync, 60 s cache| ACC
    CHAT -->|sync, batch| DOC

    ACC --- PG1
    DOC --- PG2
    DOC --- S3
    CHAT --- PG3
    CHAT --- RDS
    RET --- PG4
    ING --- PG5
    ING --- RDS
    AUD --- PG6
    MOD --- RDS

    MOD --> VLLM
    MOD --> TEI_E
    MOD --> TEI_R

    DOC -.->|events| BUS
    ING -.->|events| BUS
    CHAT -.->|events| BUS
    ACC -.->|events| BUS
    BUS -.->|fanout| ING
    BUS -.->|fanout| DOC
    BUS -.->|fanout| AUD
```

**Ключевое свойство схемы:** единственный «горячий» синхронный путь — `gateway → chat →
retrieval → models`. Всё, что связано с загрузкой и обновлением документов, идёт
асинхронно через шину и не влияет на латентность чата.

---

## 5. Каталог сервисов

| Сервис | Ответственность | Владеет данными | Синхронный API | Публикует события | Потребляет |
|---|---|---|---|---|---|
| **gateway** | Точка входа: TLS, OIDC-валидация, rate limit, маршрутизация, проксирование SSE, единый Problem-JSON | — (Redis: лимиты, кэш scope) | публичный `/v1/**` | — | — |
| **access** | Пользователи, роли, пространства, членство, решения `authorize`, выпуск act-токенов | `pg-access` | `/v1/authorize`, `/v1/me`, `/v1/spaces/*/members`, `/v1/tokens:act` | `access.policy.changed.v1` | `documents.deleted.v1` (очистка ACL-ссылок) |
| **documents** | Документы, версии, wiki-метаданные, оглавление, обратные ссылки, каталог, presigned upload | `pg-docs`, `s3://docs` | `/v1/documents`, `/v1/uploads`, `/v1/spaces` | `documents.version.created.v1`, `documents.deleted.v1`, `documents.metadata.updated.v1` | `ingest.completed.v1`, `ingest.failed.v1` |
| **ingest** | Оркестрация pipeline: парсинг → чанкинг → эмбеддинги → запись индекса → swap; ретраи, прогресс | `pg-ingest`, Redis-очередь | `/v1/jobs`, `/v1/reindex`, `/v1/jobs/{id}` | `ingest.stage.changed.v1`, `ingest.completed.v1`, `ingest.failed.v1` | `documents.version.created.v1`, `documents.deleted.v1` |
| **retrieval** | Гибридный поиск (vector + lexical), RRF, rerank, ACL-фильтр, управление namespace/alias индекса | `pg-index` (pgvector) | `/v1/search`, `/v1/index/*`, `/v1/playground` | — (только метрики) | `documents.metadata.updated.v1`, `documents.deleted.v1` |
| **chat** | Сессии и сообщения, query rewriting, оркестрация RAG, сборка цитат, SSE-стрим, feedback | `pg-chat`, Redis | `/v1/sessions`, `/v1/sessions/{id}/messages` | `chat.message.completed.v1` | `documents.deleted.v1` |
| **models** | Единый шлюз к моделям: completions (stream), embeddings, rerank; реестр моделей, квоты, учёт токенов, fallback | Redis (квоты, кэш эмбеддингов) | `/v1/chat/completions`, `/v1/embeddings`, `/v1/rerank`, `/v1/models` | `models.usage.recorded.v1` | — |
| **audit** | Append-only журнал: кто, что, когда, результат; запросы и экспорт для админа | `pg-audit` | `/v1/events`, `/v1/events/export` | — | все доменные события |

**Почему именно так, а не иначе:**

- `documents` и `ingest` разделены: у них разная нагрузка (сотни запросов/с vs тяжёлый GPU-батчинг),
  разные профили масштабирования и разные причины сбоев. Слияние сделало бы загрузку документа
  зависимой от доступности парсера.
- `retrieval` выделен в отдельный сервис, чтобы индекс можно было масштабировать и переезжать
  с pgvector на Qdrant без изменения `chat`.
- `chat` не имеет права обращаться к БД документов напрямую — только через API `documents`
  (получение метаданных для цитат) и `retrieval` (фрагменты). Это позволяет менять модель
  хранения документов независимо.
- `access` — отдельный сервис, потому что решения об авторизации нужны всем, а политика меняется
  чаще, чем доменная логика. Один сервис-источник правды исключает расхождение ACL.
- `audit` вынесен из доменных сервисов: запись в журнал не должна влиять на латентность,
  журнал нельзя потерять при откате доменного сервиса, и он должен быть неизменяемым.
- **Нет отдельного сервиса «admin».** Админ-функции — это те же доменные операции с другой
  ролью (`admin`), проверяемой в `access`. Отдельный сервис-фасад добавил бы слой без
  ответственности и стал бы вторым местом для логики прав.

### 5.1 Что запрещено

- Прямой доступ к чужой БД (включая read-only реплики и «быстрый SELECT для отчёта»).
- Синхронные цепочки длиннее 3 переходов; вызовы «сервис A → B → C → D» в одном запросе.
- Общие ORM-модели/миграции между сервисами; общий код — только сгенерированные из контрактов клиенты.
- Двухфазный коммит и распределённые транзакции.
- Бизнес-логика в gateway (кроме маршрутизации, authN и лимитов).
- Хранение копии чужих данных «на всякий случай» дольше TTL кэша.

---

## 6. Потоки данных

### 6.1 Загрузка документа (асинхронный pipeline)

```mermaid
sequenceDiagram
    autonumber
    actor A as Админ
    participant GW as gateway
    participant D as documents
    participant S3 as MinIO
    participant BUS as NATS
    participant I as ingest
    participant M as models
    participant R as retrieval

    A->>GW: POST /v1/uploads
    GW->>D: создать upload
    D-->>A: presigned PUT (15 мин)
    A->>S3: PUT файл напрямую
    A->>GW: POST /v1/documents {upload_id, space_id}
    GW->>D: создать документ + версию v1 (status=pending)
    D->>BUS: documents.version.created.v1
    D-->>A: 202 {document_id, version_id}

    BUS->>I: version.created
    I->>I: parse → chunk (структурный, 500–800 ток.)
    I->>M: POST /v1/embeddings (батчи 32–128)
    M-->>I: векторы (кэш по content_hash)
    I->>R: POST /v1/index/namespaces/{ns}/chunks:batchUpsert
    I->>R: POST /v1/index/namespaces/{ns}:swap
    I->>BUS: ingest.completed.v1
    BUS->>D: ingest.completed
    D->>D: status=ready, published_at=now
    loop каждые 2 с, пока не ready
        A->>GW: GET /v1/documents/{id}/status
    end
```

**Прогресс** отдаётся через `ingest.stage.changed.v1` → gateway/SSE-канал статусов;
UI не обязан ходить в ingest напрямую.

### 6.2 Вопрос в чате (горячий путь)

```mermaid
sequenceDiagram
    autonumber
    actor U as Сотрудник
    participant GW as gateway
    participant C as chat
    participant RET as retrieval
    participant M as models
    participant D as documents
    participant A as access

    U->>GW: POST /v1/sessions/{id}/messages (SSE)
    GW->>A: scope пользователя (кэш 60 с)
    GW->>C: сообщение + act-токен
    C->>C: query rewrite по истории (≤ 3 cообщ.)
    C->>RET: POST /v1/search {query, top_k=50, acl}
    RET->>M: embeddings(query)
    RET->>RET: vector ∥ lexical → RRF → top-30
    RET->>M: rerank(top-30) → top-6
    RET-->>C: чанки + scores + якоря
    C->>D: batch resolve документов (кэш)
    C->>M: POST /v1/chat/completions (stream)
    M-->>C: токены
    C-->>GW: SSE: meta → retrieval → delta* → citation* → done
    GW-->>U: поток
    C->>C: persist message + citations
```

**Бюджет латентности (p95, 1 GPU):** rewrite 250 мс · search+rerank 550 мс · TTFT генерации
1.2 с · полный ответ 8 с · overhead 300 мс.

### 6.3 Обновление документа (без простоя)

```mermaid
sequenceDiagram
    autonumber
    participant D as documents
    participant BUS as NATS
    participant I as ingest
    participant R as retrieval
    participant C as chat

    D->>D: создать version v2 (is_current=false)
    D->>BUS: documents.version.created.v1 (mode=update)
    BUS->>I: событие
    I->>I: diff чанков по content_hash
    I->>R: batchUpsert в staging ns (только изменения)
    I->>R: POST /v1/index/namespaces/{staging}:swap {alias: space-42}
    Note over R: alias swap атомарен,<br/>старые векторы живут до TTL 10 мин
    I->>BUS: ingest.completed.v1
    BUS->>D: v2.is_current=true, v1.archived
    BUS->>C: инвалидация кэша цитат пространства
```

Пока идёт индексация, чат продолжает отвечать по v1. Переключение — одна операция над
алиасом, поэтому читатели видят либо старую, либо новую версию, но не «полупустой» индекс.

### 6.4 Удаление документа

`documents.deleted.v1` → `ingest` отменяет активные job'ы и удаляет чанки из всех namespace →
`audit` фиксирует факт. `retrieval` исключает namespace/документ из выдачи немедленно
(soft-delete флаг), физическая очистка — фоном. Чат-кэш цитат инвалидируется по тому же событию.

---

## 7. Синхронные контракты

### 7.1 Стиль

- REST/JSON, OpenAPI 3.1, `snake_case` в теле, `kebab-case` в путях.
- Ошибки — RFC 7807 `application/problem+json` с полями `type`, `title`, `status`, `code`,
  `detail`, `trace_id`, `errors[]`.
- Идемпотентность — заголовок `Idempotency-Key` (обязателен для POST, создающих сущности),
  TTL 24 ч, хранится в Redis сервиса-владельца.
- Пагинация — курсорная: `?cursor=&limit=` (max 100), ответ `{items, next_cursor}`.
- Версионирование — `/v1/`; ломающие изменения только через `/v2/`.
- Трассировка — W3C `traceparent` + `X-Request-Id`; `X-Correlation-Id` для бизнес-операций.
- Таймауты обязательны на каждом клиенте; ретраи — только идемпотентные, с jitter,
  ≤ 2 попыток, с учётом бюджета вызывающего.

### 7.2 Матрица взаимодействий

| От | К | Метод / путь | Протокол | Таймаут | Ретраи | Circuit breaker | Зачем |
|---|---|---|---|---|---|---|---|
| gateway | access | `POST /v1/tokens:act`, `GET /internal/v1/principals/{id}/scope` | REST | 80 мс | 1 | да | Выпуск act-токена и scope |
| gateway | documents | `GET /v1/**` | REST | 300 мс | 0 (GET — 1) | да | Wiki |
| gateway | chat | `POST /v1/sessions/{id}/messages` | REST+SSE | 120 с (idle 30 с) | нет после 1-го байта | да | Чат |
| chat | retrieval | `POST /v1/search` | REST | 600 мс | 1 | да | Поиск фрагментов |
| chat | models | `POST /v1/chat/completions` | REST+SSE | 60 с (idle 20 с) | 1 до 1-го токена | да | Генерация |
| retrieval | models | `POST /v1/embeddings` | REST | 150 мс | 1 | да | Вектор запроса |
| retrieval | models | `POST /v1/rerank` | REST | 250 мс | 1 | да | Переранжирование |
| ingest | models | `POST /v1/embeddings` | REST, батч | 30 с | 3 с backoff | да | Индексация |
| ingest | retrieval | `POST /v1/index/**` | REST | 10 с | 3 (идемпотентно) | да | Запись индекса |
| chat | documents | `POST /v1/documents:batchResolve` | REST | 200 мс | 1 | да | Заголовки для цитат |
| chat | access | `POST /v1/authorize` | REST | 80 мс | 1 | да | Проверка доступа к сессии |

### 7.3 Семантика поиска (важнейший внутренний контракт)

`POST /v1/search` в `retrieval`:

- на входе — `query`, `top_k`, `mode` (`hybrid|vector|lexical`), `space_ids[]`,
  `filters` (`doc_type`, `updated_after`), `rerank {enabled, top_n, threshold}`;
- на выходе — `results[]` с `chunk_id`, `document_id`, `version_id`, `space_id`,
  `heading_path`, `text`, `anchor` (`#chunk-<id>`), `page_from/page_to`,
  `score_vector`, `score_lexical`, `score_fused`, `score_rerank`, `rank`;
- **ACL-правило:** сервис обязан отфильтровать результаты по `space_ids` из act-токена,
  даже если вызывающий передал более широкий список. Расширение прав невозможно по конструкции.
- `cache: false` по умолчанию для админских/отладочных вызовов.

Полная спецификация — [`contracts/openapi/retrieval-service.yaml`](contracts/openapi/retrieval-service.yaml).

---

## 8. Асинхронные контракты

### 8.1 Шина

**NATS JetStream** (дефолт): малый операционный след, at-least-once, durable consumers,
subject-фильтры. **Альтернатива** для крупных инсталляций — Kafka (тот же CloudEvents-конверт,
меняется только адаптер публикации; контракты не меняются). Внутренняя очередь ingest
(Redis/Celery) — это **не** шина интеграции: она не видна другим сервисам.

### 8.2 Конверт

Все события — CloudEvents 1.0, JSON:

```json
{
  "specversion": "1.0",
  "id": "01J9F3K8Y6Q2N7V4M1X0T5B8ZC",
  "source": "documents",
  "type": "documents.version.created.v1",
  "subject": "doc/8f14e45f/ver/3",
  "time": "2026-11-29T17:04:11.512Z",
  "datacontenttype": "application/json",
  "dataschema": "https://contracts.internal/schemas/documents.version.created.v1.json",
  "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
  "data": { "document_id": "8f14e45f", "version_id": "v3", "space_id": "hr", "sha256": "…", "mode": "update" }
}
```

### 8.3 Каталог событий

| Тип | Издатель | Потребители | Ключ партиции | Назначение |
|---|---|---|---|---|
| `documents.version.created.v1` | documents | ingest | `document_id` | Запуск/обновление индексации |
| `documents.metadata.updated.v1` | documents | retrieval, audit | `document_id` | Смена ACL/пространства → переиндексация метаданных |
| `documents.deleted.v1` | documents | ingest, retrieval, chat, access, audit | `document_id` | Каскадное удаление |
| `ingest.stage.changed.v1` | ingest | documents (UI-прогресс), audit | `job_id` | Прогресс обработки |
| `ingest.completed.v1` | ingest | documents, audit | `document_id` | Публикация версии |
| `ingest.failed.v1` | ingest | documents, audit | `document_id` | Ошибка + причина |
| `chat.message.completed.v1` | chat | audit, analytics | `session_id` | Учёт качества, аудит вопросов |
| `access.policy.changed.v1` | access | gateway, documents, retrieval | `space_id` | Инвалидация кэшей прав |
| `models.usage.recorded.v1` | models | audit, billing (этап 2) | `model` | Учёт токенов |

### 8.4 Гарантии и правила

- **Доставка at-least-once**, упорядоченность — в пределах ключа партиции (по `document_id`).
- **Outbox pattern:** доменная запись и событие пишутся в одной транзакции в таблицу `outbox`;
  отдельный relay публикует и помечает отправленным. Гарантирует «нет события без данных».
- **Идемпотентность потребителя:** дедуп по `id` события (таблица `consumed_events`, TTL 7 дней).
- **Ретраи:** экспоненциальный backoff 1→2→4→8→16 с, максимум 5 попыток, затем DLQ
  с алертом; ручной replay из DLQ через админ-эндпоинт.
- **Совместимость:** только аддитивные изменения в пределах `.v1`; удаление/переименование
  поля — новый тип `.v2` и параллельная публикация обоих на время миграции.
- **Схемы:** JSON Schema в `contracts/schemas/`, проверяются в CI (AsyncAPI + ajv).

Полное описание каналов — [`contracts/asyncapi.yaml`](contracts/asyncapi.yaml).

---

## 9. Аутентификация и авторизация

### 9.1 Два уровня токенов

1. **Пользовательский JWT** от IdP (OIDC, RS256, TTL 15 мин + refresh). Проверяется только
   в `gateway`, дальше не проксируется в доменные сервисы.
2. **Act-токен** (внутренний, TTL 60 с, подпись EdDSA ключом `access`, публичные ключи
   раздаются сервисам через env `ACT_KEYS` — карта `kid → PEM`). Содержит: `sub`, `roles[]`,
   `spaces[]` (эффективный scope), `session_id`, `act` (кто инициировал),
   `aud = "consultant-internal"`.

Доменные сервисы валят act-токен локально (без сетевого вызова), проверяют подпись, `aud`
и `exp`, и используют `spaces` как ACL-фильтр. Это снимает сетевой хоп с каждого запроса и
не даёт вызывающему расширить права.

`aud` единый, а не «по сервису»: токен передаётся по цепочке `gateway → chat → retrieval/models`,
и привязка к конкретному сервису сломала бы делегирование. Ограничение прав даёт не `aud`,
а claim `spaces` — сервис всё равно видит только то, что разрешено пользователю.

### 9.2 Поток

```mermaid
sequenceDiagram
    participant U as Браузер
    participant GW as gateway
    participant IDP as IdP
    participant A as access
    participant S as любой сервис

    U->>GW: cookie / Bearer
    GW->>IDP: JWKS (кэш 10 мин)
    GW->>A: POST /v1/tokens:act {sub, aud}
    Note over GW,A: кэш act-токена 45 с по (sub, aud)
    A-->>GW: act-токен (roles, spaces)
    GW->>S: запрос + X-Act-Token
    S->>S: verify подпись, aud, exp → ACL scope
```

### 9.3 Правила

- **Fail-closed** для мутаций: `access` недоступен → 503, операция не выполняется.
- **Кэш 45–60 с** для чтения допустим; изменение политики публикует
  `access.policy.changed.v1` для немедленной инвалидации.
- **Никаких прав в URL или теле запроса.** `space_ids` в теле поиска — лишь сужение,
  не расширение.
- Админские эндпоинты проверяют роль `admin` в act-токене **и** дублируют проверку в сервисе
  (defense in depth).
- Секреты подписи — в Vault/K8s Secret, ротация 90 дней, поддержка двух активных ключей (kid).

---

## 10. Владение данными

| Схема БД | Владелец | Основные таблицы |
|---|---|---|
| `access` | access | `users`, `roles`, `spaces`, `space_members`, `policies`, `outbox` |
| `docs` | documents | `documents`, `document_versions`, `toc_nodes`, `doc_links`, `outbox` |
| `chat` | chat | `sessions`, `messages`, `citations`, `feedback` |
| `index` | retrieval | `namespaces`, `aliases`, `chunks`, `embeddings`, `chunk_terms` |
| `ingest` | ingest | `jobs`, `job_stages`, `chunk_diffs`, `consumed_events` |
| `audit` | audit | `events` (append-only, partitioned by month) |

Кросс-сервисные данные не дублируются, кроме **проекций для чтения** (например, `chat`
кэширует `document_title` для цитат на 5 минут с инвалидацией по событию). Проекция всегда
помечена как кэш и никогда не является источником правды.

**Ссылочная целостность между сервисами** — только через события и «мягкие» ссылки
(`space_id`, `document_id`), проверяемые при чтении: если сущность исчезла, сервис отдаёт
`410 Gone` и чистит ссылку.

---

## 11. Консистентность и распределённые сценарии

| Сценарий | Тип | Компенсация при сбое |
|---|---|---|
| Загрузка документа | Saga (orchestrated by events): create version → ingest → index → publish | `ingest.failed.v1` → `status=failed`, документ виден только админу, retry из UI |
| Обновление версии | Saga с атомарным swap | swap не выполнен → старая версия остаётся активной, job в DLQ |
| Удаление | Saga: soft-delete → события → физическая очистка | Повторная доставка идемпотентна; «сироты» подметает ночной GC |
| Смена ACL | Событие → переиндексация метаданных | До переиндексации retrieval применяет ACL из `documents` (fail-closed при расхождении) |

**Правило:** пользователь никогда не видит частично проиндексированный документ. Видимость
переключается флагом `is_current`/алиасом, а не по мере записи чанков.

---

## 12. Отказоустойчивость и деградация

| Отказ | Влияние | Поведение системы |
|---|---|---|
| `retrieval` недоступен | Чат не может найти контекст | 503 «поиск временно недоступен», **никакой генерации без контекста**; wiki продолжает работать |
| `models` (LLM) недоступен | Нет генерации | 503 + `Retry-After`; очередь запросов с лимитом; retrieval и wiki живы |
| `models` (embeddings) недоступен | Не индексируются новые документы | Job в `retry_wait`, алерт; чат деградирует до lexical-поиска (флаг `LEXICAL_FALLBACK=true`) |
| `ingest` перегружен | Загрузки в очереди | Прогресс `queued`, приоритет обновлениям над первичной загрузкой |
| `access` недоступен | Нет новых решений | Мутации — 503 (fail-closed); чтение — 60-секундный кэш, затем 503 |
| `documents` недоступен | Нет wiki | Чат отвечает, но цитаты без заголовков (деградированный вид) |
| `audit` недоступен | Журнал не пишется | Non-blocking: события буферизуются в outbox, алерт; доменные операции не блокируются |
| `Redis` недоступен | Нет кэша/лимитов | Rate limit → консервативный локальный; кэш → промахи; SSE fanout → single-instance режим |
| Шина недоступна | Обновления не доезжают до индекса | Загрузки принимаются, статус `queued`, алерт; после восстановления — реплей из outbox |

**Принцип деградации:** лучше честный отказ, чем ответ без источников. Любая деградация
отражается в UI и в метрике `degraded_mode`.

---

## 13. Масштабирование и развёртывание

```mermaid
flowchart TB
    subgraph k8s["Kubernetes"]
        subgraph ns_app["ns: consultant (HPA по CPU/RPS)"]
            GW2[gateway ×2..6]
            DOC2[documents ×2..8]
            CHAT2[chat ×2..10]
            RET2[retrieval ×2..8]
            ACC2[access ×2..6]
            AUD2[audit ×2]
        end
        subgraph ns_ing["ns: ingest (KEDA по длине очереди)"]
            ING2[ingest workers ×1..20]
        end
        subgraph ns_gpu["ns: models (node pool GPU, taints)"]
            MOD2[models ×1..N]
            V2[vLLM ×1..2]
            TEI2[TEI embeddings ×1..4]
            TEIR[TEI reranker ×1..2]
        end
    end
    PG[(PostgreSQL:<br/>primary + 2 replica<br/>PgBouncer)] --- k8s
    S3B[(MinIO cluster)] --- k8s
    NATS2{{NATS 3-node}} --- k8s
```

| Сервис | Метрика автоскейла | Min/Max | Особенность |
|---|---|---|---|
| gateway | RPS, p95 | 2/6 | держит SSE-соединения (long-lived), лимит на под |
| chat | RPS, активные SSE | 2/10 | сессии в PostgreSQL, соединения не липкие (pub/sub) |
| retrieval | RPS, p95 | 2/8 | при >5M чанков — выделенный пул + реплики индекса |
| documents | RPS | 2/8 | presigned upload снимает трафик файлов с пода |
| ingest | длина очереди (KEDA) | 1/20 | ограничение параллелизма GPU-вызовов семафором |
| models | GPU utilization, очередь | 1/N | отдельный node pool, `nvidia.com/gpu` limits |
| audit | RPS | 1/2 | пишет батчами |

**Прочие механики:** PodDisruptionBudget на все доменные сервисы; NetworkPolicy
(default-deny, разрешены только объявленные пары); mTLS между сервисами (Linkerd/Istio);
read-replica для wiki-чтения; партиционирование `messages` и `audit.events` по месяцам;
HNSW `m=16, ef_construction=64`, `ef_search` 40–100.

---

## 14. Наблюдаемость

- **Единый trace на запрос**: `gateway → chat → retrieval → models` + спаны
  `rewrite`, `vector_search`, `lexical_search`, `rerank`, `llm_ttft`, `llm_total`.
- **RED-метрики** на каждый сервис + доменные: `retrieval_recall_sample`,
  `answers_without_citations_ratio`, `ingest_queue_depth`, `index_swap_duration`,
  `gpu_cache_hit_ratio`.
- **SLO-дашборды**: Chat (TTFT, total, error rate), Ingest (throughput, failure, lag),
  Wiki (p95, 5xx), Bus (lag per consumer, DLQ size).
- **Алерты**: p95 TTFT > 4 c (5 мин), DLQ > 0, очередь ingest > 200, 5xx > 2 %,
  расхождение alias ↔ документы, `answers_without_citations > 5 %`.
- Логи — JSON, `trace_id`, без полных текстов документов и вопросов (только хэши и длины).

---

## 15. Версионирование и тестирование контрактов

| Артефакт | Правило | Проверка в CI |
|---|---|---|
| REST API | `/v1`, аддитивные изменения; breaking → `/v2` + 6 мес. параллельно | `oasdiff breaking` |
| События | `.v1`, аддитивно; breaking → новый тип | JSON Schema backward-compat check |
| OpenAPI | спека — источник клиентов | `spectral lint`, `schemathesis` (fuzz), генерация TS/Python клиентов |
| AsyncAPI | каналы + схемы | `asyncapi validate` |
| Потребитель/поставщик | Pact-контракты для 6 ключевых пар | `pact verify` в пайплайне |
| ACL | матрица «роль × действие × ресурс» | e2e-тесты на утечку |

**Контрактные тесты обязательны** для пар: chat→retrieval, chat→models, ingest→retrieval,
ingest→models, documents→(события)→ingest, gateway→access.

---

## 16. Архитектурные решения (ADR)

| ID | Решение | Альтернативы | Обоснование |
|---|---|---|---|
| ADR-1 | Микросервисы по бизнес-возможностям, 7 сервисов | Модульный монолит | Разные профили нагрузки (GPU-батчинг vs миллисекундный поиск), независимое масштабирование и релизы; при этом 7, а не 20 — границы укрупнены осознанно |
| ADR-2 | Синхронный REST + SSE, без gRPC на первом этапе | gRPC, GraphQL | Браузерный SSE нативный, отладка проще, кодогенерация из OpenAPI достаточна; gRPC оставлен точкой роста для retrieval |
| ADR-3 | NATS JetStream как шина | Kafka, RabbitMQ, Redis Streams | Малый ops-след, at-least-once и durable consumers «из коробки»; Kafka — альтернатива при >10k msg/s |
| ADR-4 | Act-токены вместо синхронной проверки прав на каждый запрос | Централизованный PDP-вызов | −1 сетевой хоп на горячем пути, ACL нельзя расширить на стороне вызывающего |
| ADR-5 | Один кластер PostgreSQL, отдельные схемы | Отдельный кластер на сервис | Экономия на эксплуатации при сохранении логической изоляции; выделение отдельного кластера — при росте >5 TB |
| ADR-6 | pgvector как дефолтный векторный стор | Qdrant, Milvus | Меньше компонентов, транзакционность с метаданными; абстракция `VectorStore` позволяет переезд без изменения API |
| ADR-7 | Атомарный alias swap для обновлений | In-place update с флагом | Гарантия «никогда не видно половину документа»; стоимость — временное двойное хранение векторов (TTL 10 мин) |
| ADR-8 | Outbox + at-least-once + идемпотентные потребители | Exactly-once, 2PC | Exactly-once дорого и хрупко; идемпотентность дешевле и проверяема |
| ADR-9 | Нет отдельного admin-сервиса | Backoffice-сервис | Админ — роль, а не домен; отдельный сервис дублировал бы права и логику |
| ADR-10 | Gateway — BFF на FastAPI, а не Envoy + ext_authz | Envoy/Lua, Nginx + auth_request | Для MVP важнее скорость разработки и тестируемость: один процесс, обычные тесты, тот же стек. Таблица маршрутов (`x-routes`) и контракт не меняются, поэтому замена на Envoy при масштабировании не затронет сервисы |

---

## 17. Открытые вопросы

1. **Источник истины для ACL документов** при массовом импорте из SharePoint: тянуть права
   из источника или администрировать в приложении? (влияет на `documents.metadata.updated.v1`)
2. **Мультитенантность** (несколько юрлиц): потребует `tenant_id` во всех контрактах — заложить
   сейчас или после пилота?
3. **Квоты на GPU**: жёсткий лимит на пользователя или общий пул с приоритетами?
4. **Хранение вопросов** для аналитики: сырые тексты или только эмбеддинги/хэши (ПДн)?
5. **RPO для журнала аудита** — допустима ли потеря последних 60 с при аварии?

---

## 18. Артефакты и структура репозитория

```
contracts/
  CONVENTIONS.md              # правила API и событий
  openapi/
    gateway-public.yaml       # композитный публичный контракт
    access-service.yaml
    documents-service.yaml
    ingest-service.yaml
    retrieval-service.yaml
    chat-service.yaml
    models-service.yaml
    audit-service.yaml
  asyncapi.yaml               # каналы, конверт, гарантии
  schemas/                    # JSON Schema событий (по файлу на тип)
  examples/                   # примеры запросов/ответов для тестов
services/
  gateway/ access/ documents/ ingest/ retrieval/ chat/ models/ audit/
apps/web/
deploy/
  docker-compose.yml
  helm/
```

**Порядок реализации:** contracts → gateway + access (сквозной auth) → documents (wiki, upload)
→ models (mock-провайдер, затем реальный) → ingest → retrieval → chat → audit → нагрузочные
и контрактные тесты. На каждом шаге — работающий вертикальный срез, а не «всё сразу».
