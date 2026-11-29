# Пилот: сервис `pilot` (канарейка процесса)

**Волна:** 0.5 · **Контракт:** [`contracts/openapi/pilot-service.yaml`](../../contracts/openapi/pilot-service.yaml)
**Правила:** [`AGENTS.md`](../../AGENTS.md) · **Время:** 30–60 минут

## Зачем

Проверить связку «бриф → Codex → приёмочные тесты DeepSeek» на дешёвой задаче, прежде чем
запускать боевые сервисы. Пилот специально маленький, но содержит паттерны, на которых
обычно ломается интеграция: идемпотентность, RFC 7807, ACL-фильтрация, пагинация,
мягкое удаление, `operationId` из контракта.

**Это не прототип продукта.** После приёмки папку можно удалить (или оставить как пример).

## Стек пилота (упрощён намеренно)

- FastAPI + SQLite-файл `pilot.db` (без Postgres, Docker, NATS, S3, act-токенов).
- Аутентификация — только `X-Dev-User: <id>:<roles>:<spaces>` (см. `AGENTS.md` §5).
- Порт 8095, запуск: `uvicorn app.main:app --port 8095`.
- Зависимости — из `services/_template/pyproject.toml` (FastAPI, uvicorn, pytest, httpx).

## API

| Метод | Путь | Примечание |
|---|---|---|
| GET | `/healthz`, `/readyz` | `readyz` проверяет БД, при недоступной — 503 |
| POST | `/v1/echo` | `Idempotency-Key` обязателен, ответ 201 |
| GET | `/v1/echo` | `limit` 1..100 (по умолчанию 20), `cursor`, свежие сверху |
| GET | `/v1/echo/{echoId}` | 404 если нет/чужое, 410 если удалено |
| DELETE | `/v1/echo/{echoId}` | 204; повторный DELETE → 410 |

## Данные (SQLite)

```sql
echoes(
  id TEXT PRIMARY KEY,              -- ULID
  message TEXT NOT NULL,
  space_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',   -- queued | done
  created_at TEXT NOT NULL,         -- RFC 3339 UTC
  deleted_at TEXT
);
idempotency(
  actor TEXT NOT NULL,
  key TEXT NOT NULL,
  request_hash TEXT NOT NULL,       -- sha256(body)
  echo_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (actor, key)
);
```

## Инварианты

1. **Идемпотентность.** Ключ скоупится парой `(actor, key)`.
   - тот же ключ + тот же `request_hash` → 201, тот же `id`, заголовок `Idempotency-Replayed: true`;
   - тот же ключ + другой `request_hash` → 422 `IDEMPOTENCY_KEY_REUSED`;
   - нет заголовка → 422 `MISSING_IDEMPOTENCY_KEY`.
2. **ACL.** `space_id` записи должен входить в `spaces` из `X-Dev-User`. Чужое —
   `404 ECHO_NOT_FOUND` (не 403: не раскрываем существование). Список фильтруется так же.
3. **Удаление мягкое.** `deleted_at` заполняется, `GET` → 410 `ECHO_DELETED`,
   `DELETE` повторно → 410, из списка запись исчезает.
4. **Ошибки** — только `application/problem+json` с полями `type`, `title`, `status`, `code`.
5. **Пагинация.** `next_cursor` — непрозрачная строка; при последней странице `null`.
   `limit` вне 1..100 → 422 `VALIDATION_ERROR`.
6. **`operationId`** в `/openapi.json` совпадают с контрактом (это проверяется отдельно).

## Что должно быть в репозитории

```
services/pilot/
  pyproject.toml
  Dockerfile
  README.md                  # запуск, curl-примеры
  app/main.py                # приложение, роутеры
  app/db.py                  # SQLite, схема, миграция при старте
  app/config.py
  tests/test_pilot_unit.py   # свои unit-тесты (не заменяют приёмочные)
```

## Критерии приёмки

Внешние приёмочные тесты — `tests/acceptance/test_pilot.py` (их пишет DeepSeek, менять нельзя):

1. `/healthz` и `/readyz` отвечают 200.
2. Создание → 201, `status=queued`, `GET` по id возвращает те же поля.
3. Без `Idempotency-Key` → 422 `MISSING_IDEMPOTENCY_KEY`.
4. Повтор с тем же ключом и телом → тот же `id` + `Idempotency-Replayed: true`.
5. Тот же ключ, другое тело → 422 `IDEMPOTENCY_KEY_REUSED`.
6. Чужое пространство: `GET` по id → 404, в списке отсутствует.
7. Пагинация: 3 записи, `limit=2` → страницы без дублей, все 3 находятся.
8. `limit=1000` и `limit=0` → 422.
9. `DELETE` → 204, затем `GET` → 410, повторный `DELETE` → 410, в списке нет.
10. Неизвестный id → 404.
11. Тело ошибки — `application/problem+json` с корректными `status` и `code`.

## Вне рамок

События, act-токены, Postgres, Docker, NATS, S3, фоновые воркеры, метрики Prometheus,
админ-эндпоинты. Пилот не масштабируется и не деплоится.

## Отчёт

Строго по `AGENTS.md` §10. Отдельно укажи: сколько времени заняло, что в брифе было
неоднозначным, чего не хватило. Это важнее самого кода — по ответу будет понятно,
готов ли процесс к волне 1.
