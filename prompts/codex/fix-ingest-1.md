Одна правка сервиса `ingest` (worktree `feat/ingest`, текущий каталог — его корень).

Функционально 7/7 приёмочных тестов и surface-проверка пройдены. Осталось:

## Ruff

```powershell
cd services/ingest
& ..\..\.venv\Scripts\python.exe -m ruff check app tests
```

41 нарушение — приведи к нулю (`--fix` где безопасно, остальное вручную).
Поведение, коды ошибок и формат событий не менять.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять `operationId`, маршруты, схему БД.

## Отчёт

Что изменил, вывод ruff.
