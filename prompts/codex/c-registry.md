Ты реализуешь новый сервис `registry` (последний в фазе C). Worktree — текущий каталог.

## Читать

1. `AGENTS.md`.
2. `contracts/openapi/registry-service.yaml` — **закон**, менять нельзя.
3. `contracts/openapi/evaluation-service.yaml` — откуда берётся оценка (только чтение).
4. `services/evaluation/` — ближайший по стилю сервис.
5. `services/_template/`.

## Задача

Реестр версий моделей и LoRA-адаптеров: регистрация, активные развёртывания по алиасу,
история деплоев, откат, списание версий.

### Обязательно

- Все эндпоинты и `operationId` из контракта.
- Своя БД `registry`, Alembic (миграции при старте контейнера), идемпотентный `Idempotency-Key`, outbox.
- **Регистрация:** уникальность `(alias, version)` → 409 `VERSION_EXISTS`; `kind=adapter`
  без `evaluation_id` → 422 `EVALUATION_REQUIRED`; для адаптера проверить оценку через
  `evaluation` (`GET /v1/evaluations/{id}` с проброшенным `X-Act-Token`):
  не найдена → 422 `EVALUATION_NOT_FOUND`, статус не `succeeded` → 422 `EVALUATION_NOT_COMPLETED`.
  Если `metrics` не переданы — взять `accuracy/groundedness/citation_quality` из оценки.
- **Деплой:** только `admin`; версия должна быть в статусе `registered` или `evaluated`;
  если уже активна → 409 `ALREADY_ACTIVE`; предыдущая активная версия того же алиаса
  переводится в `evaluated` (не `retired`). Пишется запись `deployments` (action=deploy,
  previous_version_id) и событие.
- **Откат:** `alias` обязателен; цель — `to_version_id` или предыдущая активная версия
  из истории деплоев; нет цели/цель retired → 409 `NO_PREVIOUS_DEPLOYMENT`;
  action=rollback, previous_version_id = текущая активная.
- **Списание:** активную версию списать нельзя → 409 `ACTIVE_DEPLOYMENT`.
- **События:** `registry.model.registered.v1`, `registry.model.deployed.v1`,
  `registry.model.rolled_back.v1` через outbox.
- **Метаданные:** `/v1/registry/meta` — алиасы (`consultant`), базовые модели Qwen2.5-7B/14B, статусы.
- Dockerfile: `EXPOSE 8092`, слушать **8092**,
  `CMD ["sh","-c","alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8092 --no-access-log"]`.
- Тесты: API, уникальность версии, деплой/откат/списание, проверка оценки через MockTransport,
  события, идемпотентность.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/registry`
- `EVALUATION_URL=http://localhost:8091`
- `AUTH_DEV_MODE=true`, `NATS_URL`, `NATS_STREAM=CONSULTANT`

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`, другие сервисы.
- Ходить в чужие БД; только HTTP-клиент к evaluation.

## Проверка

```powershell
cd services/registry
..\..\.venv\Scripts\python.exe -m ruff check --no-cache app tests
```

Тесты прогонит лид. Все `operationId` обязательны.

## Отчёт

Форма `AGENTS.md` §10 + правила деплоя, как выбирается цель отката, что с активной версией.
