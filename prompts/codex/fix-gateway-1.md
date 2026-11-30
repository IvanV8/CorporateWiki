Ты исправляешь замечания приёмки сервиса `gateway` (worktree `feat/gateway`, текущий каталог — его корень).

Функционально шлюз работает: health, 401 без сессии, `/internal` → 404, неизвестный путь → 404.
Осталось два пункта.

## 1. `/openapi.json` отключён

`GET /openapi.json` возвращает 404, поэтому нельзя сверить реализацию с контрактом
(`scripts/check_contract_surface.py` получает 404). Включи `openapi_url` (по умолчанию),
`docs_url`/`redoc_url` можно оставить выключенными.

## 2. Ruff

`python -m ruff check app tests` (из `services/gateway`) даёт 16 нарушений.
Приведи к нулю (`--fix` где безопасно). Поведение не менять.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять формат ошибок, cookie, маршруты, таблицу `x-routes`.

## Проверка

```powershell
cd services/gateway
& ..\..\.venv\Scripts\python.exe -m ruff check app tests
```

Запуск сервиса и pytest не требуется.

## Отчёт

Что изменил, вывод ruff, доступен ли `/openapi.json`.
