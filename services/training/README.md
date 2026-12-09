# Training Service

Задания дообучения SFT / LoRA / QLoRA. В режиме `mock` встроенный тренер имитирует шаги и метрики.
В режиме `worker` сервис ставит задания в очередь, а дообучение выполняет воркер на хосте.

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
| `TRAINER_MODE` | `mock` (имитация) или `worker` (воркер на хосте) |
| `WORKER_TOKEN` | `dev-worker-token` в dev. Для режима `worker` вне dev задайте собственный токен. |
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
При создании задания сервис сохраняет до 200 одобренных примеров в `jobs.examples` (JSONB).
Снимок относится к заданию и остаётся прежним при изменении набора. У заданий, созданных до миграции
`training_0002`, снимок пустой. Перед переключением на воркер отмените такие задания в очереди и создайте их заново.

## Воркер на хосте

Запустите сервис с `TRAINER_MODE=worker` и задайте один `WORKER_TOKEN` в окружении сервиса и воркера.
Воркер запрашивает задание вместе со снимком. Пустая очередь возвращает `204`.

```bash
curl -X POST http://localhost:8089/internal/v1/training/claim \
  -H "X-Worker-Token: $WORKER_TOKEN"
```

Во время обучения воркер отправляет метрики в `POST /internal/v1/training/jobs/{id}:progress`.
Сервис сохраняет их для SSE. Воркер завершает задание через `POST /internal/v1/training/jobs/{id}:finish`
и передаёт `status`, а также `artifact_uri`, `error` и `examples_trained` при наличии.
Если передан `examples_trained`, `Job.examples_used` отражает фактическое количество примеров.

Отмена переводит `queued` или `running` в `cancelled`. Воркер останавливает обучение при `409 JOB_NOT_RUNNING`
на следующем `:progress`. Запрос `:finish` для отменённого задания возвращает `409 JOB_CANCELLED`.
