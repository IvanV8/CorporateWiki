# Training Service

Задания дообучения SFT / LoRA / QLoRA. В dev-контуре тренер работает в mock-режиме
(`mock: true`): шаги и метрики имитируются, состояния, журнал и SSE — настоящие.

## Запуск

```powershell
docker compose -f deploy/docker-compose.yml up -d --build training
```

Порт 8089, БД `training`, миграции — `alembic upgrade head`.

## Переменные

| Переменная | По умолчанию |
|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://consultant:consultant@localhost:5432/training` |
| `DATASET_URL` | `http://localhost:8088` |
| `GPU_NAME` / `GPU_MEMORY_GB` | `AMD Radeon RX 6800 XT` / `16` |
| `TRAINING_STEP_INTERVAL` | `0.5` |

## Пример

```bash
curl -X POST http://localhost:8089/v1/training/jobs \
  -H 'X-Dev-User: alice:admin:hr' -H 'Idempotency-Key: <uuid>' \
  -H 'Content-Type: application/json' \
  -d '{"dataset_id":"<id>","base_model":"Qwen/Qwen2.5-7B-Instruct","method":"qlora"}'
```

Прогресс: `GET /v1/training/jobs/{id}/events` (SSE), отмена — `POST /v1/training/jobs/{id}:cancel`.
Задание создаётся только на наборе с одобренными примерами.
