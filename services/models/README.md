# Models gateway

Шлюз к локальным vLLM / Ollama (OpenAI API) / TEI и HTTP mock. Бизнес-БД и миграций нет.
Настроенные runtime URL — единственные адреса HTTP-запросов. Редиректы и proxy из
окружения отключены. В MODELS_CONFIG указывайте только локальные рантаймы.

## Запуск

Из корня репозитория, PowerShell:

```powershell
.venv\Scripts\python.exe -m pip install --keyring-provider disabled -e './services/models[dev]'
$env:AUTH_DEV_MODE = 'true' # Только разработка. По умолчанию false.
$env:REDIS_URL = 'redis://localhost:6379/0'
$env:NATS_URL = 'nats://localhost:4222'
$env:MODELS_CONFIG = '[{"id":"qwen2.5-14b-instruct","kind":"chat","runtime":"mock","url":"http://localhost:8090","capabilities":["stream"],"is_default":true},{"id":"bge-m3","kind":"embedding","runtime":"mock","url":"http://localhost:8090","dimension":1024},{"id":"bge-reranker-v2-m3","kind":"rerank","runtime":"mock","url":"http://localhost:8090"}]'
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir services/models --port 8086
```

Mock запускается отдельно лидом из `tools/mocks/models_mock.py`. Для реального
рантайма замените `url` и `runtime`. URL может оканчиваться на `/v1`; двойной `/v1`
не добавляется. TEI использует `/embed`, `/rerank`, `/health`; остальные рантаймы —
`/v1/chat/completions`, `/v1/embeddings`, `/v1/rerank`. Проверка здоровья vLLM:
`/health`; Ollama/mock: `/v1/models`. Наличие rerank API зависит от рантайма.

Docker build из каталога сервиса:

```powershell
docker build -t consultant-models services/models
docker run --rm -p 8086:8086 --env MODELS_CONFIG --env REDIS_URL --env NATS_URL --env AUTH_DEV_MODE consultant-models
```

Сетевые имена рантаймов/Redis/NATS должны разрешаться внутри контейнера.
Compose и инфраструктурные файлы не менялись.

## Переменные окружения

| Имя | Значение по умолчанию / назначение |
|---|---|
| `MODELS_CONFIG` | `[]`, JSON-массив моделей; пустой реестр означает readyz=503 |
| `REDIS_URL` | Dev: `redis://localhost:6379/0` |
| `NATS_URL` | Dev: `nats://localhost:4222`; существующий JetStream stream должен принимать `models.usage.recorded.v1` |
| `AUTH_DEV_MODE` | `false`; только при `true` разрешён `X-Dev-User` |
| `ACT_KEYS` | `{}`, JSON `{kid: public_pem}`; приватные ключи шлюзу не нужны |
| `ACT_AUDIENCE` | `models` |
| `ACT_ISSUER` | Не задан; при задании проверяется JWT issuer |
| `RATE_LIMIT_RPS` | `10` на subject; фиксированное секундное окно |
| `TTFT_SECONDS` | `20`; срок первого содержательного токена на одну модель |
| `TOTAL_TIMEOUT_SECONDS` | `120`; общий срок chat, включая fallback |
| `EMBEDDING_TTL_SECONDS` | `2592000`, 30 дней |
| `USAGE_FLUSH_SECONDS` | `5` |
| `LOG_LEVEL` | `INFO` |

Модель: обязательные `id`, `kind` (`chat`, `embedding`, `rerank`), `runtime`
(`vllm`, `ollama`, `tei`, `mock`), `url`; для embedding обязателен `dimension`.
Опционально: `enabled=true`, `status=ready`, `is_default=false`, `capabilities=[]`,
`context_window=32768`, `max_batch` по kind: chat=1, embedding=128, rerank=100.
URL не должен содержать пароль или токен.
Идентификаторы уникальны. Модель выбирается явно по `model`.

## API

Используется `X-Act-Token` или `Authorization: Bearer ...`, JWT EdDSA/RS256 с
проверкой `kid`, подписи, `exp`, `aud`, `sub`. `/v1/usage` доступен только роли
`admin`. `user` в chat-запросе должен совпадать с subject токена. В dev заголовок
имеет формат `<id>:<roles через запятую>:<spaces через запятую>`.

Примеры для Bash; для PowerShell используйте `curl.exe` и соответствующее
экранирование JSON:

```bash
curl -H 'X-Dev-User: alice:admin:space-a' http://localhost:8086/v1/models
curl -H 'X-Dev-User: alice:admin:space-a' -H 'Content-Type: application/json' \
  -d '{"model":"qwen2.5-14b-instruct","messages":[{"role":"user","content":"Как оформить отпуск?"}]}' \
  http://localhost:8086/v1/chat/completions
curl -N -H 'X-Dev-User: alice:admin:space-a' -H 'Content-Type: application/json' \
  -d '{"model":"qwen2.5-14b-instruct","stream":true,"messages":[{"role":"user","content":"Как оформить отпуск?"}]}' \
  http://localhost:8086/v1/chat/completions
curl -H 'X-Dev-User: alice:admin:space-a' -H 'Content-Type: application/json' \
  -d '{"model":"bge-m3","input":["Первый фрагмент","Второй фрагмент"]}' \
  http://localhost:8086/v1/embeddings
curl -H 'X-Dev-User: alice:admin:space-a' -H 'Content-Type: application/json' \
  -d '{"model":"bge-reranker-v2-m3","query":"отпуск","documents":[{"id":"a","text":"Порядок отпуска"},{"id":"b","text":"Командировка"}],"top_n":1}' \
  http://localhost:8086/v1/rerank
curl -H 'X-Dev-User: alice:admin:space-a' 'http://localhost:8086/v1/usage?group_by=model'
curl http://localhost:8086/healthz
curl http://localhost:8086/readyz
curl http://localhost:8086/metrics
```

Chat SSE: `data: {"object":"chat.completion.chunk",...}` и финальный `[DONE]`;
в последний чанк добавляется `model_fallback_used`. Fallback разрешён при
5xx/сетевой ошибке/таймауте до первого содержательного токена. Role-only чанки
буферизуются до него. После токена повтор запрещён. Ошибка после начала SSE
возвращается последним data-сообщением Problem, без `[DONE]`: HTTP-статус уже
отправлен. При обрыве закрывается HTTP-запрос к рантайму, лог `cancelled=true`.

`fallback.enabled` по умолчанию true; `fallback.models` задаёт порядок кандидатов.
Если список пуст, используются остальные chat-модели в порядке MODELS_CONFIG.
`X-Timeout-Ms` сокращает общий срок запроса, но не увеличивает серверный предел.
При недоступности кандидатов: 503 `MODEL_UNAVAILABLE`, `Retry-After: 30`.

Embeddings: не более 128 текстов и 256 KiB тела запроса; `cached` для каждого
элемента; проверка размерности, конечности и ненулевой нормы. По умолчанию L2,
`normalize=false` сохраняет исходный масштаб. Redis содержит исходный вектор,
ключ `emb:{model}:{sha256(model + text)}`; различие `truncate` проверяется при
чтении кэша. При отказе Redis кэш считается промахом, квота работает локально.
Rerank: до 100 документов, score по убыванию, стабильный порядок равных score
по исходному index, rank от 1. `return_documents=true` добавляет исходный документ.

## Учёт и события

Агрегаты usage в памяти процесса, по модели, пользователю и дню UTC; после рестарта
они сбрасываются. `from`/`to` фильтруют время записей включительно; нужен часовой
пояс в ISO timestamp. `group_by=model|user|day`.
Для смешанных моделей при группировке user/day поле `model` равно `*`.
Токены embeddings/rerank и chat SSE без upstream usage оцениваются как длина текста
/ 4. Non-stream использует usage рантайма. Cache hits не считаются повторными
токенами инференса. После закрытия SSE записывается и частичное использование.

Каждые 5 секунд новые записи переносятся в Redis `models:outbox`, затем
публикуются через NATS JetStream с подтверждением. Каждое сообщение — CloudEvent
1.0 с отдельным data по `models.usage.recorded.v1.json`; текстов запросов в нём нет.
`Nats-Msg-Id` стабилен при повторе. Нужен заранее настроенный stream NATS; шлюз
не меняет инфраструктуру. Доставка at least once, получатель дедуплицирует event id.
После пяти неудачных попыток с backoff запись попадает в `models:usage:dlq`,
увеличивается `models_usage_dlq_total`. Redis-lock координирует relay реплик.

## Проверки и ограничения

```powershell
.venv\Scripts\python.exe -m pytest services/models/tests -q --cov=app --cov-report=term-missing
```

В текущей песочнице сервис, Python, pytest и Docker build не запускались по
указанию задачи. Тесты подготовлены для запуска лидом. Они используют HTTP mock
transport и fakeredis, GPU и внешняя сеть не нужны. Контрактные схемы читаются
из исходных файлов без изменений.

Из-за требования «только Redis» outbox и DLQ реализованы Redis-структурами,
не SQL-таблицами. До flush записи остаются в памяти. При отказе Redis они
сохраняются в памяти до восстановления; аварийная остановка в этот момент
может потерять незафиксированную пачку. Redis для надёжной доставки требует
персистентности. Агрегаты usage и резервные квоты локальны каждой реплике.
Нет обучения, GPU-управления, RAG и бизнес-БД. Для миграций здесь нет данных.
