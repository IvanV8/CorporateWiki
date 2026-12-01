Ты реализуешь сервис `audit` (волна 3) в репозитории `consultant`. Текущий каталог — worktree `feat/audit`.

## Прочитай (только это)

1. `AGENTS.md`.
2. `docs/briefs/08-audit.md` — твоё ТЗ.
3. `contracts/openapi/audit-service.yaml` — контракт, менять нельзя.
4. `ARCHITECTURE.md` — §8 (события), §10, §12, §14.
5. `contracts/asyncapi.yaml` и `contracts/schemas/*.json` — все типы событий.
6. Для стиля: `services/documents/app/events/` (durable consumer на JetStream).

## Задача

Append-only журнал действий: потребляет доменные события из NATS JetStream, отдаёт
админу поиск и экспорт. Не блокирует доменные операции, не хранит текстов документов
и вопросов.

## Обязательно

- Все эндпоинты контракта: `/v1/events` (GET), `/v1/events/{id}`, `/v1/events/export`,
  `/internal/v1/events` (POST, резервный приём пачки), health/metrics.
  **`operationId` ровно как в контракте.**
- Потребление из стрима `CONSULTANT` (durable consumer) по subject'ам:
  `documents.>`, `ingest.>`, `chat.>`, `access.>`, `models.>`.
- Идемпотентность: `INSERT ... ON CONFLICT (event_id) DO NOTHING`.
- Маппинг события в `action` (`document.deleted`, `document.indexed`, `policy.changed`,
  `chat.answered`, `ingest.failed`, ...) и `outcome` (`success|failure|denied`).
- Таблица `events` партиционирована по месяцам (`PARTITION BY RANGE (occurred_at)`).
- PII: вырезать запрещённые ключи (`content`, `text`, `question`, `message`) из `details`
  на входе; тест на это — в своих тестах.
- Неизменяемость: нет `UPDATE`/`DELETE` в API; триггер, запрещающий изменение строк.
- Экспорт CSV: потоком; больше 50 000 строк — 202 + `export_id`.
- Ошибка записи не роняет потребитель: событие в локальный `retry`, метрика.
- Dockerfile: `EXPOSE 8087`, слушать **8087**.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/audit`
- `NATS_URL=nats://localhost:4222`, `NATS_STREAM=CONSULTANT`
- `REDIS_URL=redis://localhost:6379/0`, `AUTH_DEV_MODE=true`

## Проверка

Запускать тесты не требуется. Сверься сам: все `operationId` на месте; неизвестные
события не приводят к падению; `details` очищается от запрещённых ключей.

## Границы

- Не менять `deploy/**`, `contracts/**`, `tests/acceptance/**`, `docs/**`, `ARCHITECTURE.md`.
- Не менять другие сервисы.

## Отчёт

План 10–15 строк, затем код; в конце — отчёт по `AGENTS.md` §10 и явно: как маппятся
события, как обеспечивается неизменяемость, что попадает в `retry`.
