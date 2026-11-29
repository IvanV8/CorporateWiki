Ты исправляешь замечания приёмки сервиса `documents` (worktree `feat/documents`, текущий каталог — его корень).

Функционально 6 из 7 приёмочных тестов проходят. Осталось два пункта.

## 1. Дедупликация не срабатывает до завершения индексации

`services/documents/app/domain/service.py` ищет дубль так:

```python
select(Document.id).join(Version, Version.id == Document.current_version_id)
```

`current_version_id` заполняется только после `ingest.completed.v1`. Поэтому, если
загрузить один и тот же файл дважды до индексации, второй запрос создаёт документ (202),
а должен возвращать **409 `DUPLICATE_CONTENT`** с `existing_document_id`.

Проверяй совпадение `sha256` среди **всех версий любого живого документа того же
пространства** (join по `Version.document_id == Document.id`, `Document.deleted_at IS NULL`),
а не только по `current_version_id`. То же — при переносе документа в другое пространство.

## 2. Ruff

`python -m ruff check app tests` (из `services/documents`) даёт 68 нарушений.
Приведи к нулю (`--fix` где безопасно). Поведение не менять.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять коды ошибок, формат ответов, схему БД (кроме индекса, если нужен для запроса).

## Проверка

```powershell
cd services/documents
& ..\..\.venv\Scripts\python.exe -m ruff check app tests
```

Запуск сервиса и pytest не требуется.

## Отчёт

Что изменил в запросе дедупликации, вывод ruff.
