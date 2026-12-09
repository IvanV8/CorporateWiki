# Evaluation Service

Сервис сравнивает базовую модель и адаптер на одобренных примерах из `dataset`.
Прогоны выполняются в mock-режиме и сохраняют результат по каждому вопросу.

## Запуск

Для локального запуска нужны отдельная база PostgreSQL `evaluation`, запущенный
сервис `dataset` и поток NATS JetStream `CONSULTANT` с темами
`events.evaluation.run.completed.v1` и `events.evaluation.run.failed.v1`.
Выполните из корня worktree.

```powershell
cd services/evaluation
..\..\.venv\Scripts\python.exe -m pip install --keyring-provider disabled -e '.[dev]'
$env:AUTH_DEV_MODE = 'true'
..\..\.venv\Scripts\python.exe -m alembic upgrade head
..\..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8091 --no-access-log
```

Контейнер собирается командой `docker build -t dsh-evaluation services/evaluation`
из корня worktree. При старте контейнер применяет миграции и слушает порт
`8091`. При запуске передайте адреса PostgreSQL, `dataset` и NATS, доступные
из контейнера. `/healthz` проверяет, что процесс отвечает, `/readyz` проверяет
базу и фоновые задачи. Метрики Prometheus доступны на `/metrics`.

## Переменные окружения

| Переменная | Значение по умолчанию | Назначение |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://consultant:consultant@localhost:5432/evaluation` | База сервиса, значение для dev |
| `DATASET_URL` | `http://localhost:8088` | Адрес сервиса наборов |
| `NATS_URL` | `nats://localhost:4222` | Адрес NATS |
| `NATS_STREAM` | `CONSULTANT` | Поток JetStream для исходящих событий |
| `EVENTS_ENABLED` | `true` | Включает публикацию из outbox. В тестах можно отключить публикацию |
| `AUTH_DEV_MODE` | `false` | В dev включает заголовок `X-Dev-User` |
| `ACT_KEYS` | `{}` | JSON-объект с публичными ключами, индексированными по `kid` |
| `ACT_ISSUER` / `ACT_AUDIENCE` | `access` / `evaluation` | Ожидаемые `iss` и `aud` act-токена |
| `ENV` / `LOG_LEVEL` | `dev` / `INFO` | Среда запуска и уровень логирования |
| `EVAL_CASE_INTERVAL` | `0.2` | Интервал оценки вопросов в секундах |
| `SSE_POLL_INTERVAL` | `0.1` | Интервал чтения прогресса SSE в секундах |

## Примеры запросов

Укажите действующий `dataset_id` и новый UUID в `Idempotency-Key`. При
запуске с JWT передайте `X-Act-Token` вместо `X-Dev-User`.

```bash
curl -X POST http://localhost:8091/v1/evaluations \
  -H 'X-Dev-User: alice:admin:hr' \
  -H 'Idempotency-Key: 8f22a841-da74-4ddd-89da-d389f2429250' \
  -H 'Content-Type: application/json' \
  -d '{"dataset_id":"<dataset_id>","baseline_model":"Qwen/Qwen2.5-7B-Instruct","candidate_model":"qwen2.5-7b-qlora-v1","sample_size":50}'

curl -N 'http://localhost:8091/v1/evaluations/<run_id>/events' -H 'X-Dev-User: alice:admin:hr'
curl 'http://localhost:8091/v1/evaluations/<run_id>/results' -H 'X-Dev-User: alice:admin:hr'
curl -X POST 'http://localhost:8091/v1/evaluations/<run_id>:cancel' -H 'X-Dev-User: alice:admin:hr'
```

При отмене сохраняются записанные результаты и частичные метрики. Поток SSE
завершается событием `done` со статусом `cancelled`. Для завершённого прогона
SSE воспроизводит сохранённые результаты и итоговый статус.

## Проверки

Запустите из каталога `services/evaluation`.

```powershell
..\..\.venv\Scripts\python.exe -m ruff check --no-cache app tests
$env:EVALUATION_TEST_DATABASE_URL = 'postgresql+asyncpg://consultant:consultant@localhost:5432/evaluation_test'
..\..\.venv\Scripts\python.exe -m pytest
```

Для интеграционных тестов укажите `EVALUATION_TEST_DATABASE_URL` или
`TEST_DATABASE_URL` с адресом отдельной базы `evaluation_test` либо `evaluation`.
Тесты создают отдельные схемы и проверяют повторное применение миграций.
Запросы к `dataset` обслуживает `httpx.MockTransport`.
