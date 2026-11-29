# Сервис: audit

**Волна:** 3 · **Контракт:** [`contracts/openapi/audit-service.yaml`](../../contracts/openapi/audit-service.yaml)
**События:** потребляет все доменные события · **Правила:** [`AGENTS.md`](../../AGENTS.md)

## Задача

Append-only журнал: кто, что, когда, с каким результатом. Питается событиями из шины,
отдаёт админу поиск и экспорт. Не блокирует доменные операции и не содержит текстов
документов/вопросов.

Результат: админ видит историю загрузок, удалений, смен прав и ошибок; запись нельзя
изменить или удалить через API.

## Прочитать

- `ARCHITECTURE.md` §8 (события), §10, §12 (деградация audit), §14 (наблюдаемость).
- Свой контракт + `asyncapi.yaml` (все каналы).

## API

| Метод | Путь | Примечание |
|---|---|---|
| GET | `/v1/events` | фильтры: actor, action, entity, outcome, from/to, cursor |
| GET | `/v1/events/{id}` | |
| GET | `/v1/events/export` | CSV; > 50 000 строк → 202 + `export_id` |
| POST | `/internal/v1/events` | резервный приём пачкой, идемпотентно по `event_id` |
| GET | `/healthz`, `/readyz`, `/metrics` | |

## Данные (БД `audit`)

```
events(event_id PK, occurred_at timestamptz, source, action, entity_type, entity_id,
       actor_type, actor_id, actor_name, outcome, request_id, trace_id, ip, user_agent,
       correlation_id, details jsonb) PARTITION BY RANGE (occurred_at)
-- партиции по месяцам, создаются фоновой задачей
export_jobs(id, status, file_key, rows, created_at, finished_at)
consumed_events(event_id PK, consumed_at)
```

Индексы: `(occurred_at DESC)`, `(entity_type, entity_id)`, `(actor_id)`, `(action)`.
Retention: `AUDIT_RETENTION_DAYS` (по умолчанию 365), удаление целых партиций.

## Логика

- **Маппинг событий в действия.** Не храни сырое событие: извлекай `action`
  (`document.uploaded`, `document.deleted`, `document.indexed`, `policy.changed`,
  `chat.answered`, `ingest.failed`) и `outcome` (`success|failure|denied`).
- **Идемпотентность:** `INSERT ... ON CONFLICT (event_id) DO NOTHING`; повторная доставка
  не создаёт вторую запись (тест).
- **ПДн:** в `details` не хранить `content`, `text`, `question`; если пришло — вырезать
  на входе по списку запрещённых ключей (тест).
- **Отказоустойчивость:** ошибка записи не роняет потребителя — событие уходит в
  локальную таблицу `retry` и повторяется; метрика `audit_write_errors_total`.
- **Экспорт:** стриминг CSV; при большом объёме — файл в S3 + ссылка в ответе.
- **Неизменяемость:** нет `UPDATE`/`DELETE` в API; в БД — триггер, запрещающий
  `UPDATE`/`DELETE` строк (кроме drop партиции).

## Зависимости и моки

| Зависимость | Как обойтись |
|---|---|
| NATS | обязателен для потребления; в unit — вызов обработчика напрямую |
| S3 | экспорт в dev можно отдавать потоком, без файла |
| Доменные сервисы | не нужны: только события, генерируй фикстурами |

## Критерии приёмки

1. Публикация `documents.deleted.v1` → в `/v1/events` появилась запись
   `action=document.deleted`, `outcome=success`, с `entity_id`.
2. Двойная доставка того же `event_id` → 1 запись.
3. Событие с `content` в `data` → в `details` этого поля нет.
4. Фильтр по `actor_id` + периоду возвращает только нужное; курсор не зацикливается.
5. `export` за месяц отдаёт CSV с заголовком и ≥ 1 строкой; > 50 000 → 202 + `export_id`.
6. Прямой `UPDATE` строки журнала через SQL отклоняется триггером.
7. При остановленной БД потребитель не теряет событие: оно в `retry` и будет обработано.

## Вне рамок

UI журнала, аналитика, алерты, SIEM-интеграция.

## Вопросы лиду

Нет.
