# Registry Service

Реестр версий базовых моделей и LoRA-адаптеров хранит активную версию каждого
алиаса и историю её смены. Регистрация адаптера использует HTTP API `evaluation`.

## Запуск

Подготовьте базу PostgreSQL `registry` и поток NATS JetStream `CONSULTANT` с
subjects `events.registry.model.registered.v1`, `events.registry.model.deployed.v1`
и `events.registry.model.rolled_back.v1`. Для регистрации адаптеров запустите
`evaluation`. Из корня worktree выполните следующие команды.

```powershell
cd services/registry
..\..\.venv\Scripts\python.exe -m pip install --keyring-provider disabled -e '.[dev]'
$env:AUTH_DEV_MODE = 'true'
..\..\.venv\Scripts\python.exe -m alembic upgrade head
..\..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8092 --no-access-log
```

Для контейнерного запуска соберите `docker build -t dsh-registry services/registry`
из корня worktree. В контейнер передайте доступные ему адреса PostgreSQL,
`evaluation` и NATS. Контейнер применяет миграции перед запуском Uvicorn на порту
`8092`. `/healthz` проверяет доступность процесса, `/readyz` проверяет БД и relay
при включённой публикации. Метрики Prometheus выдаёт `/metrics`.

| Переменная | Значение по умолчанию | Назначение |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://consultant:consultant@localhost:5432/registry` | База сервиса, значение для dev |
| `EVALUATION_URL` | `http://localhost:8091` | HTTP API оценок |
| `NATS_URL` | `nats://localhost:4222` | Адрес NATS |
| `NATS_STREAM` | `CONSULTANT` | Поток JetStream для исходящих событий |
| `EVENTS_ENABLED` | `true` | Запуск relay для публикации из outbox |
| `AUTH_DEV_MODE` | `false` | В dev разрешает `X-Dev-User` |
| `ACT_KEYS` | `{}` | JSON-объект публичных ключей по `kid` |
| `ACT_ISSUER` / `ACT_AUDIENCE` | `access` / `registry` | Проверяемые `iss` и `aud` act-токена |
| `ENV` / `LOG_LEVEL` | `dev` / `INFO` | Среда запуска и уровень логирования |

Registry передаёт `X-Act-Token` в `evaluation`, поэтому при регистрации адаптера
токен должен подходить обоим сервисам. Если ожидаемые `aud` различаются,
токен может содержать обе аудитории. В dev registry также передаёт `X-Dev-User`.

## Управление версиями

- У пары `(alias, version)` может быть одна запись. Базовая модель регистрируется
  со статусом `registered`. Адаптер с оценкой `succeeded` регистрируется как
  `evaluated`. При отсутствии `metrics` берутся три метрики из оценки.
- `admin` может развернуть версию `registered` или `evaluated`. Новая версия
  становится `deployed`, прежняя активная версия того же алиаса переходит в
  `evaluated`. История сохраняет id вытесненной версии.
- При откате `admin` указывает `alias` и может передать `to_version_id`. По
  умолчанию берётся `previous_version_id` последней записи истории этого алиаса.
  Если активной версии нет, цель отсутствует, принадлежит другому алиасу или
  списана, API возвращает `NO_PREVIOUS_DEPLOYMENT`. Указание текущей активной
  версии возвращает `ALREADY_ACTIVE`.
- Списать можно неактивную версию. При попытке списать активную API возвращает
  `ACTIVE_DEPLOYMENT`.
- Регистрация и откат требуют UUID в `Idempotency-Key`. Повтор той же операции
  с тем же телом и от того же пользователя возвращает исходный ответ.

## Примеры запросов

В среде с JWT передавайте `X-Act-Token`. В примере для отката по истории сначала
разверните две версии `consultant`. Для отдельной регистрации или отката
используйте новый UUID.

```bash
curl -X POST http://localhost:8092/v1/registry/models \
  -H 'X-Dev-User: alice:admin:hr' \
  -H 'Idempotency-Key: 8f22a841-da74-4ddd-89da-d389f2429250' \
  -H 'Content-Type: application/json' \
  -d '{"alias":"consultant","kind":"base","base_model":"Qwen/Qwen2.5-7B-Instruct","version":1}'

curl -X POST 'http://localhost:8092/v1/registry/models/<model_version_id>:deploy' \
  -H 'X-Dev-User: alice:admin:hr'

curl -X POST http://localhost:8092/v1/registry/deployments \
  -H 'X-Dev-User: alice:admin:hr' \
  -H 'Idempotency-Key: e4880ce6-627d-4ecf-9313-701296942665' \
  -H 'Content-Type: application/json' \
  -d '{"alias":"consultant"}'

curl 'http://localhost:8092/v1/registry/active' -H 'X-Dev-User: alice:admin:hr'
```

## Проверки

Выполните из `services/registry`. Интеграционные тесты создают изолированные
схемы и проверяют повторное применение миграций. Запросы к `evaluation`
обслуживает `httpx.MockTransport`.

```powershell
..\..\.venv\Scripts\python.exe -m ruff check --no-cache app tests
$env:REGISTRY_TEST_DATABASE_URL = 'postgresql+asyncpg://consultant:consultant@localhost:5432/registry_test'
..\..\.venv\Scripts\python.exe -m pytest
```
