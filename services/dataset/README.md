# Dataset Service

Наборы примеров «вопрос → эталонный ответ» для дообучения.

## Запуск

```powershell
docker compose -f deploy/docker-compose.yml up -d --build dataset
```

Порт 8088, БД `dataset`. Миграции — `alembic upgrade head`.

## Переменные

| Переменная | По умолчанию |
|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://consultant:consultant@localhost:5432/dataset` |
| `AUTH_DEV_MODE` | `false` |
| `NATS_URL` / `NATS_STREAM` | `nats://localhost:4222` / `CONSULTANT` |

## Пример

```bash
curl -X POST http://localhost:8088/v1/datasets \
  -H 'X-Dev-User: curator:editor:hr' -H 'Idempotency-Key: <uuid>' \
  -H 'Content-Type: application/json' -d '{"name":"Корпоративные процессы"}'
```

Импорт: `POST /v1/datasets/{id}/import:preview` → `POST /v1/datasets/{id}/import`
(формат `csv|xlsx|jsonl`, `content_base64`). В обучение попадают только `approved`.
