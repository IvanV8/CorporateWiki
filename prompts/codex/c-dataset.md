Ты реализуешь новый сервис `dataset` (фаза C). Worktree — текущий каталог.

## Читать

1. `AGENTS.md` — правила репозитория.
2. `contracts/openapi/dataset-service.yaml` — **закон**, менять нельзя.
3. `ARCHITECTURE.md` §3–4 (структура сервиса), §8 (события).
4. `services/_template/` — стартовый скелет.
5. Для стиля: `services/documents/` (последний принятый сервис).

## Задача

Сервис наборов примеров «вопрос → эталонный ответ»: CRUD наборов и примеров,
статусная модель `draft → pending → approved | rejected`, импорт CSV/XLSX/JSONL
с предпросмотром и сопоставлением колонок, счётчики, outbox-события.

### Обязательно

- Все эндпоинты и `operationId` из контракта; расхождений нет.
- Своя БД `dataset` (Postgres), миграции Alembic, идемпотентный `Idempotency-Key`.
- **Статусы:** `approve/reject` — только роль `admin`; `editor` создаёт и редактирует
  черновики; запрещённые переходы → 409 `INVALID_TRANSITION`.
- **Импорт:**
  - `csv` — `csv.DictReader` (UTF-8, разделитель `,` или `;`);
  - `xlsx` — `openpyxl` (первый лист, первая строка — заголовки);
  - `jsonl` — по одному объекту на строку.
  - `:preview` возвращает колонки, общее число строк, первые 5 строк и предложенное
    сопоставление (по именам `question`, `reference_answer`, `source_document`, `source_version`,
    `source_url`, `category`, `department`, `bad_answer`).
  - `import` создаёт черновики в транзакции, пропускает дубли (`question`+`reference_answer`
    в этом наборе) и пустые строки; возвращает `created/skipped/errors`.
  - Лимиты: файл ≤ 10 МБ после декодирования, ≤ 5 000 строк; иначе 422 `IMPORT_TOO_LARGE`.
- **Счётчики** `examples_total/pending/approved` пересчитываются в том же запросе.
- **События:** `dataset.example.approved.v1` и `dataset.example.rejected.v1` через outbox
  (CloudEvents, как в других сервисах).
- Dockerfile: `EXPOSE 8088`, слушать **8088**; `/healthz`, `/readyz`, `/metrics`, `trace_id`.
- Тесты: API (успех/401/403/404/409/422), импорт всех трёх форматов на маленьких фикстурах,
  дубли, лимиты, ACL ролей.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/dataset`
- `AUTH_DEV_MODE=true`, ключи act выдаёт харнесс
- `NATS_URL=nats://localhost:4222`, `NATS_STREAM=CONSULTANT`

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`, другие сервисы.
- Писать в чужие БД.

## Проверка

Тесты прогонит лид. Сам проверь:

```powershell
cd services/dataset
..\..\.venv\Scripts\python.exe -m ruff check --no-cache app tests
```

Все `operationId` из контракта реализованы; миграция применяется на пустой БД.

## Отчёт

По форме `AGENTS.md` §10 + как хранятся примеры, как считается маппинг, что происходит
при повторном импорте того же файла.
