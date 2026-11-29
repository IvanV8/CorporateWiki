Ты исправляешь замечания приёмки сервиса `models` (worktree `feat/models`, текущий каталог — его корень).

Функционально 6/6 приёмочных тестов проходят. Осталось два пункта.

## 1. Нет `operationId` на маршрутах

Сверка `/openapi.json` с контрактом падает: в рантайм-схеме отсутствуют `operationId`.
Добавь ровно эти значения (они зафиксированы в `contracts/openapi/models-service.yaml`):

| Метод | Путь | operation_id |
|---|---|---|
| GET | `/healthz` | `models.healthz` |
| GET | `/readyz` | `models.readyz` |
| GET | `/v1/models` | `models.listModels` |
| POST | `/v1/chat/completions` | `models.chatCompletions` |
| POST | `/v1/embeddings` | `models.createEmbeddings` |
| POST | `/v1/rerank` | `models.rerank` |
| GET | `/v1/usage` | `models.getUsage` |

`/metrics` в контракте отсутствует — это допустимо, оставь как есть.

## 2. Ruff

`python -m ruff check app tests` (из `services/models`) даёт 28 нарушений.
Приведи к нулю (`--fix` где безопасно). Поведение не менять.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять формат SSE-чанков, коды ошибок, логику fallback.

## Проверка

```powershell
cd services/models
& ..\..\.venv\Scripts\python.exe -m ruff check app tests
```

Запуск сервиса и pytest не требуется.

## Отчёт

Список добавленных operation_id, вывод ruff.
