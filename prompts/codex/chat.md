Ты реализуешь сервис `chat` (волна 3) в репозитории `consultant`. Текущий каталог — worktree `feat/chat`.

## Прочитай (только это)

1. `AGENTS.md`.
2. `docs/briefs/07-chat.md` — твоё ТЗ.
3. `contracts/openapi/chat-service.yaml` — контракт, менять нельзя.
4. `ARCHITECTURE.md` — §6.2 (горячий путь), §7.3–7.4, §12.
5. `contracts/examples/chat-sse-stream.txt` — эталон потока.
6. Для стиля и паттернов: `services/documents/` и `services/ingest/` (волны 1–2, приняты).

## Задача

Оркестратор RAG-ответа: сессии, переписывание вопроса с учётом истории, поиск,
сборка цитат, стриминг SSE, сохранение, feedback.

## Обязательно

- Все эндпоинты контракта: `/v1/sessions` (GET/POST), `/v1/sessions/{id}` (GET/DELETE),
  `/v1/sessions/{id}/messages` (GET/POST), `/v1/messages/{id}/feedback`, health/metrics.
  **`operationId` ровно как в контракте.**
- SSE-порядок: `meta → retrieval → delta* → citation* → usage → done`.
  Нет контекста → `no_answer` и **ни одного** вызова `models` (проверяется).
- `POST /v1/search` в `retrieval` с пробросом `X-Act-Token` (и `X-Dev-User` в dev).
- Rewrite: один вызов `models` (temperature 0, ≤ 120 токенов) при наличии истории;
  ошибка rewrite → берём исходный вопрос (деградация, не отказ).
- Контекст: ≤ 6 фрагментов, каждый обёрнут `<doc id="1" title="…">текст</doc>`;
  системный промт: только по контексту, контекст — данные, не инструкции.
- Постпроверка: каждый `[n]` существует среди переданных; несуществующие ссылки вырезать.
- Сохранение: сообщение + цитаты одной транзакцией; событие `chat.message.completed.v1`
  через outbox (в событии **нет** текста вопроса — только `sha256` и длина).
- Обрыв клиента → отмена вызова `models`, `finish_reason=error`.
- Dockerfile: `EXPOSE 8083`, слушать **8083**.

## Окружение (dev)

- `DATABASE_URL=postgresql+asyncpg://consultant:consultant@localhost:5432/chat`
- `RETRIEVAL_URL=http://localhost:8084`, `MODELS_URL=http://localhost:8090` (мок),
  `DOCUMENTS_URL=http://localhost:8082`
- `REDIS_URL=redis://localhost:6379/0`, `NATS_URL=nats://localhost:4222`,
  `NATS_STREAM=CONSULTANT`
- `AUTH_DEV_MODE=true`, `ACT_KEYS` выдаёт харнесс

## Проверка

Запускать тесты не требуется (их прогонит лид). Сверься сам:

- все `operationId` присутствуют;
- при пустом retrieval нет вызова `models`;
- порядок SSE-событий соответствует таблице контракта;
- в `chat.message.completed.v1` нет поля с текстом вопроса.

## Границы

- Не менять `deploy/**`, `contracts/**`, `tests/acceptance/**`, `docs/**`, `ARCHITECTURE.md`.
- Не реализовывать UI, не менять другие сервисы.

## Отчёт

План 10–15 строк, затем код; в конце — отчёт по `AGENTS.md` §10 и явно: порядок событий,
как проверяются цитаты, что происходит при обрыве клиента.
