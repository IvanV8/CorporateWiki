# Шаблон сервиса

Стартовая точка для любого сервиса. Копируй целиком:

```powershell
Copy-Item -Recurse services/_template services/<name>
```

Затем:

1. В `pyproject.toml` поменяй `name` и `description`.
2. Реализуй роутеры по своему контракту в `app/api/`.
3. Добавь Alembic: `alembic init -t async migrations` и первую миграцию.
4. Добавь свой блок в `deploy/docker-compose.yml` (только свой).
5. Замени `/readyz` на реальную проверку БД/Redis.

## Локальный запуск

```bash
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8082
pytest -q
```

## Что уже есть

- `app/main.py` — приложение, healthcheck, единый обработчик ошибок (RFC 7807).
- `app/config.py` — `Settings` на pydantic-settings, все параметры из env.
- `tests/test_health.py` — минимальный smoke.
- `Dockerfile` с healthcheck.

## Чего нет и что нужно добавить самому

- Подключение к БД и сессия SQLAlchemy (`app/db/`).
- Проверка act-токена (`app/auth.py`) — см. `AGENTS.md` §5.
- Outbox и подписки на NATS (`app/events/`).
- Метрики Prometheus (`/metrics`).
