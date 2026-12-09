Ты дорабатываешь сервис `training`: режим реального тренера через внешний воркер. Worktree — текущий каталог.

## Контекст

Обучение на этой машине возможно только на хосте: AMD RX 6800 XT + Windows-ROCm,
контейнер GPU не видит. Поэтому сервис управляет очередью, а обучение выполняет
**воркер на хосте** (стек `train-win`, QLoRA 7B — 9,13 ГБ, проверено).

Контракт уже обновлён (менять нельзя): `contracts/openapi/training-service.yaml`,
внутренние эндпоинты:
- `POST /internal/v1/training/claim` → 200 `ClaimResponse` (job + examples) или 204;
- `POST /internal/v1/training/jobs/{jobId}:progress` → 200 `Job`;
- `POST /internal/v1/training/jobs/{jobId}:finish` → 200 `Job`;
- авторизация воркера — заголовок `X-Worker-Token` (схема `WorkerToken`).

## Задача

1. **Настройки:** `trainer_mode: "mock" | "worker"` (env `TRAINER_MODE`, default `mock`),
   `worker_token: str` (env `WORKER_TOKEN`, default `dev-worker-token`).
   В режиме `worker` встроенный mock-тренер **не запускается**; задания остаются `queued`.
2. **Снапшот примеров при создании задания:** при `POST /v1/training/jobs` сервис уже
   проверяет набор через `dataset`. Дополнительно забрать approved-примеры
   (`GET /v1/datasets/{id}/examples?status=approved&limit=200`, `X-Act-Token` создателя)
   и сохранить их в новую колонку `examples` (JSONB) задания. Миграция Alembic `0002`.
   Если примеров нет — 422 `NO_APPROVED_EXAMPLES` (как сейчас).
3. **Внутренний API (новый router):**
   - `claim`: атомарно (`FOR UPDATE SKIP LOCKED`) взять самое старое `queued` задание,
     перевести в `running`, проставить `started_at`, записать лог и событие `STARTED`;
     вернуть `{job, examples}`. Очередь пуста → 204. Только `trainer_mode=worker` и
     корректный `X-Worker-Token`, иначе 401 `INVALID_WORKER_TOKEN` / 409 `WORKER_MODE_DISABLED`.
   - `progress`: обновить `progress` (step, total_steps, epoch, loss, val_loss, gpu_mem_gb)
     и при наличии `message` добавить запись в `log`; статус должен быть `running`,
     иначе 409 `JOB_NOT_RUNNING`.
   - `finish`: `status` = `succeeded`/`failed`, `artifact_uri`, `error`, `examples_trained`;
     проставить `finished_at`, добавить лог, опубликовать `COMPLETED`/`FAILED`.
     Если задание уже отменено (`cancelled`) — 409 `JOB_CANCELLED`.
   - Отмена (`POST /v1/training/jobs/{id}:cancel`) должна работать и для `running`:
     статус `cancelled`, воркер увидит это при следующем `progress` (409) и остановится.
4. **SSE уже читает БД** — менять не нужно; проверь, что прогресс из внутреннего API виден в потоке.
5. **Тесты:** авторизация воркера (401), claim (200/204), progress (200/409), finish
   (succeeded/failed/409 cancelled), снапшот примеров при создании, миграция.
   Существующие mock-тесты должны остаться зелёными.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/training`
- `DATASET_URL=http://localhost:8088`, `WORKER_TOKEN=dev-worker-token`
- `TRAINER_MODE=worker` в compose (лид выставит сам после приёмки).

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`, другие сервисы.
- Запускать реальный GPU/тренер внутри сервиса — только воркер.

## Проверка

```powershell
cd services/training
..\..\.venv\Scripts\python.exe -m ruff check --no-cache app tests
```

Тесты прогонит лид (`TEST_DATABASE_URL` → база `training`).

## Отчёт

Форма `AGENTS.md` §10 + как хранится снапшот, что происходит при отмене во время обучения.
