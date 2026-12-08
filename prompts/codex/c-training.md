Ты реализуешь новый сервис `training` (фаза C). Worktree — текущий каталог.

## Читать

1. `AGENTS.md`.
2. `contracts/openapi/training-service.yaml` — **закон**, менять нельзя.
3. `contracts/openapi/dataset-service.yaml` — откуда берутся примеры (только чтение).
4. `ARCHITECTURE.md` §3–4, §8; `services/_template/`; стиль — `services/chat/` и `services/documents/`.
5. `docs/TRAINING-7B-RESULT.md` — какие параметры реальны на этой машине.

## Задача

Сервис заданий дообучения: очередь, прогресс, журнал, SSE, отмена, справочник моделей.
В dev-контуре тренер **mock**: шаги и метрики имитируются, но состояния, БД, события и SSE —
настоящие; поле `mock: true` в каждом задании.

### Обязательно

- Все эндпоинты и `operationId` из контракта.
- Своя БД `training`, Alembic, идемпотентный `Idempotency-Key`, outbox.
- **Создание задания:** проверить набор через `dataset` (`GET /v1/datasets/{id}` с проброшенным
  `X-Act-Token`); если набор не найден → 422 `DATASET_NOT_FOUND`; если `examples_approved == 0`
  → 422 `NO_APPROVED_EXAMPLES`. `examples_used = examples_approved`, `dataset_version` из набора.
- **Валидация гиперпараметров** по схеме; для `method=qlora` предупреждение в журнал о 4-bit,
  для `lora/sft` — о fp16; `max_seq_length` по умолчанию 512.
- **Mock-тренер:** фоновая asyncio-задача; `total_steps = ceil(examples_used / batch_size) * epochs`;
  каждые ~0.5 с шаг +1, loss убывает (старт ~2.5, шум), каждый 10-й шаг — `val_loss` и запись
  «контрольная точка сохранена»; по завершении `status=succeeded`, `artifact_uri=s3://training/<id>/adapter`.
  При `cancel` — `status=cancelled`, задача останавливается. Ошибки — `status=failed` + `error`.
- **SSE `/events`:** поток `progress` (step, total_steps, epoch, loss, val_loss, gpu_mem_gb),
  `log` (запись журнала) и финальный `done`. Работает и для завершённых заданий (отдаёт
  накопленный журнал и `done` сразу).
- **События:** `training.job.started.v1`, `training.job.completed.v1`, `training.job.failed.v1`
  через outbox.
- **Метаданные:** `GET /v1/training/meta` — Qwen2.5-0.5B/7B/14B-Instruct, методы sft/lora/qlora,
  GPU из env `GPU_NAME` (по умолчанию `AMD Radeon RX 6800 XT`), `GPU_MEMORY_GB` (16).
- Dockerfile: `EXPOSE 8089`, слушать **8089**; health/ready/metrics, `trace_id`.
- Тесты: API, валидация, отмена, SSE-формат, события.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/training`
- `DATASET_URL=http://localhost:8088`
- `AUTH_DEV_MODE=true`, `NATS_URL=nats://localhost:4222`, `NATS_STREAM=CONSULTANT`

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`, другие сервисы.
- Подключать реальный GPU/тренер в этом сервисе — только mock; реальный запуск будет отдельной задачей.

## Проверка

```powershell
cd services/training
..\..\.venv\Scripts\python.exe -m ruff check --no-cache app tests
```

Тесты прогонит лид.

## Отчёт

Форма `AGENTS.md` §10 + как считается total_steps, как устроен mock-тренер и SSE,
что происходит при отмене.
