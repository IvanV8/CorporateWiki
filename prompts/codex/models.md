Ты реализуешь сервис `models` в репозитории `consultant` (текущий каталог — worktree `feat/models`).

## Прочитай (в этом порядке, только это)

1. `AGENTS.md`.
2. `docs/briefs/03-models.md` — твоё ТЗ.
3. `contracts/openapi/models-service.yaml` — внешний контракт, менять нельзя.
4. `ARCHITECTURE.md` — только §5, §7.3–7.4, §12.
5. `tools/mocks/models_mock.py` — эталон поведения и формата ответов; `contracts/schemas/models.usage.recorded.v1.json`.

## Задача

Шлюз к локальным моделям: `chat/completions` со стримингом, `embeddings`, `rerank`,
реестр моделей, кэш эмбеддингов в Redis, fallback, квоты, учёт токенов.
Стартовая точка — `services/_template/`.

## Обязательно

- Все эндпоинты контракта: `/v1/models`, `/v1/chat/completions` (stream + non-stream,
  SSE в формате OpenAI), `/v1/embeddings` (батч ≤ 128, L2-нормализация), `/v1/rerank`
  (сортировка, `rank` с 1), `/v1/usage`, `/healthz`, `/readyz`, `/metrics`.
- Реестр моделей из `MODELS_CONFIG` (JSON), без БД; провайдеры — OpenAI-совместимые
  HTTP-эндпоинты (`vllm`, `ollama`, `tei`), плюс `mock` для разработки.
- Кэш эмбеддингов по `sha256(model + text)` в Redis, флаг `cached` на элемент.
- Fallback: при 5xx/таймауте **до первого токена** — следующая модель; после первого
  токена повтор запрещён. В non-stream ответе `model_fallback_used`.
- Отмена: обрыв клиента → отменить апстрим-запрос (не оставлять висящую генерацию).
- Все модели недоступны → 503 `MODEL_UNAVAILABLE` + `Retry-After`.
- Учёт: агрегаты в па́мяти + `models.usage.recorded.v1` пачкой (не на каждый вызов).
- Нет обращений к внешним API: только адреса из `MODELS_CONFIG`.
- Свои тесты в `services/models/tests/`: SSE ≥ 2 чанка + `[DONE]`, fallback,
  кэш эмбеддингов, лимит батча 129 → 422, rerank-порядок, 503 при выключенных моделях.
- README + блок в `deploy/docker-compose.yml` (только свой).

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `ARCHITECTURE.md`.
- Реализовывать RAG-логику (это `chat`/`retrieval`) и управление GPU.
- Хранить бизнес-данные в БД — только Redis.

## Порядок работы

1. План 10–15 строк.
2. Конфиг → провайдеры → эндпоинты → кэш/квоты → учёт.
3. `pytest -q` в `services/models`.
4. Отчёт по `AGENTS.md` §10.

Для локальной проверки подними мок: `docker compose up -d models-mock` или
`uvicorn tools.mocks.models_mock:app --port 8090`.
Контракт противоречит брифу → `CONTRACT CHANGE REQUEST`.
