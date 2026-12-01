# Стек, масштабирование и развёртывание

Короткий справочник: что на чём написано, как масштабируется и как поднять локально.
Детали решений — [`ARCHITECTURE.md`](../ARCHITECTURE.md), процесс — [`PLAN.md`](PLAN.md).

---

## 1. Стек

| Слой | Технология | Почему именно это |
|---|---|---|
| **Web** | Next.js 15 (App Router), TypeScript strict, Tailwind, shadcn/ui | SSR для wiki, стриминг через `fetch`+`ReadableStream` (EventSource не умеет POST), один язык с типами из контрактов |
| **API-сервисы** | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async), Alembic | Автогенерация OpenAPI из кода, async I/O, зрелая экосистема для RAG/парсинга |
| **БД** | PostgreSQL 16, отдельная база на сервис; `pgvector` только у `retrieval` | Один кластер — минимум эксплуатации; изоляция данных на уровне БД, запрет кросс-чтения |
| **Векторный поиск** | pgvector, HNSW (`m=16`, `ef_construction=64`, `ef_search` 40–100) | Транзакционность с метаданными, нет отдельного компонента; абстракция `VectorStore` для переезда |
| **Лексический поиск** | `tsvector` + GIN, `pg_trgm` для коротких запросов | BM25-подобный поиск без OpenSearch; критично для регламентов с точной терминологией |
| **Rerank** | `bge-reranker-v2-m3` через TEI | Cross-encoder заметно улучшает precision@6 на русскоязычных регламентах |
| **Эмбеддинги** | `bge-m3` (1024d), TEI | Мультиязычность (ru/en), работает на CPU-батчах |
| **LLM** | vLLM (prod) / Ollama (dev): Qwen2.5-14B-Instruct, fallback — 7B | Локально, OpenAI-совместимый API; vLLM даёт continuous batching и высокий throughput |
| **Очереди** | Redis + Celery (внутри `ingest`) | Очередь — деталь реализации одного сервиса, не интеграционная шина |
| **Шина событий** | NATS JetStream | Малый ops-след, at-least-once, durable consumers; Kafka — альтернатива при > 10k msg/s |
| **Файлы** | MinIO (S3 API) | Оригиналы и presigned upload; в облаке заменяется на S3 без изменения кода |
| **Auth** | OIDC (Keycloak/AD FS) + act-токены (EdDSA) | Пользователь аутентифицируется в IdP, внутри — короткоживущий токен со scope |
| **Наблюдаемость** | OpenTelemetry → Prometheus, Grafana, Loki | Единый trace `gateway → chat → retrieval → models` |
| **Тесты** | pytest, testcontainers, Vitest, Playwright, k6, RAGAS | Контракты + e2e + нагрузка + качество RAG |
| **Деплой** | Docker Compose (dev), Helm + Kubernetes (prod) | Локально без кластера, в проде — HPA/KEDA |

**Чего в стеке сознательно нет:** внешних LLM API, LangChain/LlamaIndex (пайплайн короткий
и лучше контролируется явно), отдельного векторного кластера на старте, Kafka на старте,
GraphQL.

---

## 2. Три режима запуска

| Режим | Что поднимается | Нужен ли K8s / GPU | Когда использовать |
|---|---|---|---|
| **A. Инфраструктура в Docker, сервисы на хосте** | postgres, redis, nats, minio, models-mock | нет / нет | Ежедневная разработка: `uvicorn --reload`, быстрый цикл |
| **B. Всё в Docker Compose** | 8 сервисов + инфраструктура + mock | нет / опционально | Демо, шлюзы G2–G3, проверка связки |
| **C. Kubernetes (k3d/kind локально, managed — в проде)** | те же образы + Helm | да / желательно | Проверка HPA, NetworkPolicy, отказоустойчивости; прод |

Локальный Kubernetes **не обязателен**: архитектура не требует его для работы приложения.
Он нужен только чтобы проверить автомасштабирование и сетевые политики.

---

## 3. Локальный запуск

### 3.1 Минимальный (без GPU, ~10 минут)

```bash
cp .env.example .env

# зависимости в отдельное окружение (Windows: флаг keyring обязателен, иначе pip висит)
python -m venv .venv
.venv\Scripts\python -m pip install --keyring-provider disabled --no-input --no-cache-dir -r tools/requirements-dev.txt

# инфраструктура: postgres+pgvector, redis, nats, S3-мок, мок моделей
docker compose -f deploy/docker-compose.yml up -d

# проверки
.venv\Scripts\python scripts/preflight.py
.venv\Scripts\python tools/validate_contracts.py

# сервис на хосте
cd services/documents && ..\..\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8082
```

**S3 в локальном стенде — moto, а не MinIO.** Образ `minio/minio` в этом окружении
недоступен (`pull access denied`), `quay.io` отдаёт 401. Сервис `s3` в compose поднимает
moto с поддержкой presigned URL — этого достаточно для `documents`. Бакет `docs`
создаёт сам сервис при старте.

`models-mock` на `:8090` отдаёт детерминированные эмбеддинги, rerank и SSE-стрим.
Функционально всё работает, качество ответов — нет (модель-заглушка).

### 3.2 Полный compose

Блоки сервисов добавляются по мере готовности волн (шаблон — в `deploy/docker-compose.yml`).
После волны 3: `docker compose up --build` поднимает всю систему на `http://localhost:8080`.

### 3.3 С реальной моделью на ноутбуке

| Вариант | Требования | Ожидаемая скорость |
|---|---|---|
| Ollama, `qwen2.5:7b-instruct` q4, GPU 8 ГБ | VRAM 8 ГБ | 25–40 tok/s, TTFT ~1 с |
| Ollama, та же модель, CPU (8 ядер) | RAM 16 ГБ | 3–6 tok/s, TTFT 3–6 с — для демо |
| vLLM + 14B | Linux/WSL2, GPU 24–48 ГБ | 40–70 tok/s на поток, батчинг |

На Windows практичнее Ollama; vLLM — через WSL2. `MODELS_CONFIG` указывает на нужный рантайм,
код сервисов не меняется.

### 3.4 Ресурсы локального стенда

| Профиль | RAM | CPU | Диск | GPU |
|---|---|---|---|---|
| Инфраструктура + mock | 4 ГБ | 2 | 10 ГБ | — |
| + все сервисы | 8 ГБ | 4 | 15 ГБ | — |
| + Ollama 7B (CPU) | 24 ГБ | 8 | 25 ГБ | — |
| + Ollama 7B (GPU) | 16 ГБ | 4 | 25 ГБ | 8 ГБ |

Индекс: 1 млн чанков ≈ 4 ГБ векторов + ~50 % на HNSW-граф → планировать ≥ 8 ГБ RAM
на реплику `retrieval` при миллионе чанков.

---

## 3.5 Веб-интерфейс

Веб-приложение уже в compose (сервис web, порт 3000):

`powershell
docker compose -f deploy/docker-compose.yml up -d
# открыть http://localhost:3000
# логин: admin / admin (dev-пользователь gateway)
`

Как это связано:

- UI ходит в gateway по NEXT_PUBLIC_API_BASE=http://localhost:8080 (зашит при сборке образа);
- gateway разрешает origin http://localhost:3000 и отвечает на CORS-preflight до аутентификации;
- act-токены подписываются ключами из deploy/dev-keys.env (генерируется python scripts/dev_keys_env.py,
  в git не попадает; compose подключает файл через env_file);
- пользователь dmin заведён в БД ccess через /internal/dev/users.

Разработка UI без контейнера:

`powershell
docker compose -f deploy/docker-compose.yml stop web
cd apps/web && npm install && npm run dev     # http://localhost:3000
`

После смены NEXT_PUBLIC_API_BASE образ web нужно пересобрать: значение попадает
в клиентский бандл на этапе 
pm run build.

## 4. Масштабирование

Четыре независимых уровня — масштабируются по отдельности, потому что узкие места разные.

### L1. Stateless API (gateway, chat, documents, access, audit, retrieval)

- HPA по RPS и p95 латентности, а не только по CPU (CPU у I/O-сервиса — плохой сигнал).
- Никакого состояния в процессе: сессии — Redis/Postgres, SSE-соединения — через pub/sub,
  поэтому не нужны sticky sessions.
- **Особенность SSE:** соединения долгоживущие, HPA по CPU их не видит. Метрика —
  `active_streams` через Prometheus Adapter; лимит ~800–1000 соединений на под
  (настраивается), реплики = `ceil(одновременные_пользователи / 800)`.
- PgBouncer перед Postgres: 8 реплик × 20 соединений не должны превращаться в 160 direct.

### L2. Очередь индексации (`ingest`)

- KEDA по длине очереди: 0 реплик в простое, до 20 при накоплении.
- Параллелизм ограничен GPU: семафор `EMBED_CONCURRENCY=2` на воркер; иначе 20 воркеров
  забьют очередь к моделям и p95 чата просядет.
- Приоритет: обновления документов обрабатываются раньше массового reindex.
- Масштабирование вниз — по `queue == 0` с задержкой 5 минут (не рвать активные задания).

### L3. Модели (GPU-пул)

- Отдельный node pool с taint `nvidia.com/gpu`, tolerations только у `models`.
- vLLM сам батчит запросы (continuous batching) — один процесс на GPU, реплики по числу GPU.
- HPA по `gpu_utilization` и длине очереди на инференс; минимум 1 реплика (cold start 30–60 с).
- Ориентир: 14B на L40S — 40–60 одновременных стримов при p95 TTFT < 2 с;
  проверяется k6, а не берётся на веру.
- Fallback: 7B-модель на второй реплике при деградации основной.

### L4. Данные

| Компонент | Механика роста |
|---|---|
| PostgreSQL | primary + 2 read-replica (wiki-чтение), партиционирование `messages`/`audit.events` по месяцам, PgBouncer |
| pgvector | HNSW в памяти; при > 5 млн чанков — переезд на Qdrant через интерфейс `VectorStore` (API не меняется) |
| Redis | кластерный режим, отдельные логические БД под кэш/лимиты/сессии |
| NATS | 3-узловой кластер, stream с retention по времени |
| MinIO | distributed-режим, 4 диска минимум |

**Что масштабируется «бесплатно»:** обновление документов — атомарный alias swap, поэтому
переиндексация не блокирует чтение и не требует остановки.

### Целевые показатели (проверяются k6 на G4)

| Метрика | Цель |
|---|---|
| p95 TTFT | ≤ 2 с |
| p95 полный ответ (≤ 300 токенов) | ≤ 8 с |
| p95 retrieval | ≤ 400 мс |
| 100 одновременных пользователей чата | деградация ≤ 20 % |
| ingest 100-страничного PDF | ≤ 90 с |
| Доступность | 99.5 % |

---

## 5. Kubernetes

Целевая прод-среда — да, Kubernetes. Локально — **не обязателен**; для проверки достаточно
k3d/kind.

**Что войдёт в `deploy/helm/` (волна 4):**

```
deploy/helm/
  consultant/                 # umbrella-чарт
    values.yaml               # общие: образы, ресурсы, SLO-пороги
    values-prod.yaml
  charts/
    gateway/ access/ documents/ ingest/ retrieval/ chat/ models/ audit/
```

- Deployment + Service + HPA (или KEDA `ScaledObject`) на каждый сервис.
- `PodDisruptionBudget` (minAvailable: 1) и `topologySpreadConstraints` по зонам.
- `NetworkPolicy` default-deny: разрешены только объявленные пары (`chat → retrieval`,
  `ingest → models` и т. д.).
- mTLS — Linkerd (проще Istio, без sidecar-налога на SSE).
- Миграции Alembic — Helm `pre-upgrade` hook Job, отдельный образ `*-migrate`.
- Секреты — External Secrets + Vault; пароли БД не в values.
- `ServiceMonitor` для Prometheus, алерты — `PrometheusRule`.
- Ingress только на `gateway`; `/internal/**` не маршрутизируется (уже проверяется тестом G1).
- GPU-пул: `nvidia.com/gpu` limits у `models`, tolerations, nodeAffinity.

**Чего в K8s нет и не должно быть:** stateful-сервисов в подах; БД и MinIO — managed или
отдельный кластер с оператором; локальные тома для данных.

---

## 6. Ограничения локального стенда

- **Нет настоящей отказоустойчивости:** один узел, один экземпляр каждого сервиса, падение
  контейнера = простой. Проверяется только в K8s.
- **Нет HA Postgres/NATS:** реплики и кластерные режимы доступны лишь в проде.
- **GPU-память:** 14B на 8 ГБ не влезет; для ноутбука — 7B q4 или mock.
- **Скорость:** CPU-инференс даёт TTFT в секунды, целевые 2 с достигаются только на GPU.
- **Windows:** vLLM требует Linux/WSL2; Docker Desktop должен быть запущен.

---

## 7. Статус

| Есть | Нет (по волнам) |
|---|---|
| Compose-инфраструктура, шаблон сервиса, мок моделей | Сервисы (волны 1–3) |
| Архитектура масштабирования, SLO | Helm-чарты и K8s-манифесты (волна 4) |
| План нагрузочных тестов | Сами k6-сценарии (волна 4) |
| Локальный запуск без GPU | Полный compose из 8 сервисов (после волны 3) |
