Исправление сервиса `retrieval` (worktree `feat/retrieval`, текущий каталог — его корень).

## Проблема (найдена на G3)

При вызове `models /v1/rerank` сервис отправляет `documents` как массив **строк**,
а контракт `contracts/openapi/models-service.yaml` (`RerankRequest`) требует массив
**объектов** `{id, text}`:

```yaml
documents:
  type: array
  items:
    type: object
    required: [id, text]
    properties:
      id: { type: string }
      text: { type: string, maxLength: 8000 }
```

Из-за этого rerank падает (`'str' object has no attribute 'get'`), поиск деградирует
и чат отвечает `no_answer` даже при наличии документа.

## Что сделать

1. В вызове rerank формировать `documents: [{"id": chunk_id, "text": text}, ...]`
   строго по контракту `models`.
2. `text` обрезать до 8000 символов (ограничение контракта), не теряя `id`.
3. Ответ rerank (`id`, `score`, `rank`) по-прежнему сопоставлять с чанками по `id`.
4. Проверить, нет ли других мест, где в `models` уходят неконтрактные структуры
   (`embeddings` — массив строк, это корректно).

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять семантику ACL и swap.

## Проверка

Запускать тесты не требуется. Сверься сам: payload rerank соответствует схеме
`RerankRequest` (объекты с `id` и `text`).

## Отчёт

Что изменил, как обрезается текст, как сопоставляются результаты.
