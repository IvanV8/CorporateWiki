Две правки сервиса `retrieval` (worktree `feat/retrieval`, текущий каталог — его корень).

Функционально 6/6 приёмочных тестов пройдены. Осталось:

## 1. `/openapi.json` отключён

`GET /openapi.json` возвращает 404 — нельзя сверить реализацию с контрактом.
Включи `openapi_url` (по умолчанию), `docs_url`/`redoc_url` можно оставить выключенными.

## 2. Ruff

```powershell
cd services/retrieval
& ..\..\.venv\Scripts\python.exe -m ruff check app tests
```

9 нарушений — приведи к нулю. Поведение не менять.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять семантику ACL, swap, коды ошибок.

## Отчёт

Что изменил, вывод ruff, доступен ли `/openapi.json`.
