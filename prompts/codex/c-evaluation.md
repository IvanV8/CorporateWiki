Ты реализуешь новый сервис `evaluation` (фаза C). Worktree — текущий каталог.

## Читать

1. `AGENTS.md`.
2. `contracts/openapi/evaluation-service.yaml` — **закон**, менять нельзя.
3. `contracts/openapi/dataset-service.yaml` — откуда берутся вопросы (только чтение).
4. `services/training/` — ближайший по духу сервис (очередь, mock-исполнитель, SSE, outbox).
5. `services/_template/`.

## Задача

Оценка моделей на контрольном наборе: прогон вопросов из `dataset`, сравнение базовой
и дообученной модели, метрики, построчные результаты, SSE-прогресс, отмена.

### Обязательно

- Все эндпоинты и `operationId` из контракта.
- Своя БД `evaluation`, Alembic, идемпотентный `Idempotency-Key`, outbox.
- **Создание прогона:** проверить набор через `dataset` (`GET /v1/datasets/{id}` с `X-Act-Token`);
  нет набора → 422 `DATASET_NOT_FOUND`; `examples_approved == 0` → 422 `NO_APPROVED_EXAMPLES`.
  Забрать approved-примеры (`GET /v1/datasets/{id}/examples?status=approved&limit=200`),
  взять первые `sample_size`.
- **Mock-оценка:** фоновая asyncio-задача; для каждого вопроса детерминированно
  (hash от `question` + модель) определить `baseline_ok` и `candidate_ok` так, чтобы
  кандидат был не хуже baseline в среднем; `verdict`: `ok` если candidate_ok,
  `missing_source` если нет `source_document` и ответ неверный, иначе `wrong`.
  Задержка на вопрос ~0.2 с (настраивается `EVAL_CASE_INTERVAL`).
- **Метрики:** `accuracy` = доля candidate_ok, `baseline_accuracy` = доля baseline_ok,
  `groundedness` и `citation_quality` — производные (не хуже baseline), округление до 4 знаков.
- **SSE `/events`:** `progress` (completed, total, accuracy), `case` (готовый вопрос),
  `done` (итоговый статус). Работает и для завершённых прогонов.
- **Отмена:** `POST /v1/evaluations/{id}:cancel` → `cancelled`, задача останавливается; 409 если уже завершён.
- **События:** `evaluation.run.completed.v1` / `evaluation.run.failed.v1` через outbox.
- **Метаданные:** `GET /v1/evaluations/meta` — базовая модель Qwen2.5-7B/14B-Instruct,
  адаптер `qwen2.5-7b-qlora-v1`, список метрик.
- Dockerfile: `EXPOSE 8091`, слушать **8091**, миграции при старте
  (`CMD ["sh","-c","alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8091 --no-access-log"]`).
- Тесты: API, валидация, отмена, метрики, SSE-формат, события. Тесты не должны требовать
  внешнего dataset — используй MockTransport, как в `services/training/tests/conftest.py`.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/evaluation`
- `DATASET_URL=http://localhost:8088`
- `AUTH_DEV_MODE=true`, `NATS_URL`, `NATS_STREAM=CONSULTANT`

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`, другие сервисы.
- Подключать реальный инференс — только mock; реальная оценка будет отдельной задачей.

## Проверка

```powershell
cd services/evaluation
..\..\.venv\Scripts\python.exe -m ruff check --no-cache app tests
```

Тесты прогонит лид. Все `operationId` из контракта обязательны.

## Отчёт

Форма `AGENTS.md` §10 + как считается вердикт, как строятся метрики, что при отмене.
