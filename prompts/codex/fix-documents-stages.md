Исправление сервиса `documents` (worktree `feat/documents`, текущий каталог — его корень).

## Проблема (найдена на G2)

`ingest` публикует `ingest.stage.changed.v1` со стадиями из контракта
(`contracts/schemas/ingest.stage.changed.v1.json`):

```
fetch | parse | chunk | embed | write_index | swap | publish
```

А `documents` в `app/events/consumer.py` ждёт **другой** словарь
(`queued | parsing | chunking | embedding | indexing | swapping | done | failed`) и падает
с `ValueError("Invalid ingest progress")` → обработка события ретраится и уходит в ошибку,
документ никогда не становится `ready`.

Лог G2: `PUT /internal/.../content 422` и `event_processing_failed: Invalid ingest progress`.

## Что сделать

1. Принимать стадии **из контракта**, маппить в статусы документа:
   `fetch → pending`, `parse → parsing`, `chunk → chunking`,
   `embed/write_index/swap/publish → embedding`.
2. Старое словарь-написание оставь как совместимость (если приходит — обрабатывать так же),
   но неизвестную стадию не роняй в исключение: логируй warning и игнорируй событие
   (идемпотентность важнее строгости).
3. `progress` по-прежнему валидировать в диапазоне 0..100.

Проверь, что `status=ready` по-прежнему выставляется только по `ingest.completed.v1`.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять схему БД и формат ответов API.

## Проверка

Запускать тесты не требуется. Сверься сам: обе схемы стадий обрабатываются,
неизвестная стадия не приводит к исключению.

## Отчёт

Что изменил, как маппятся стадии, что происходит с неизвестной стадией.
