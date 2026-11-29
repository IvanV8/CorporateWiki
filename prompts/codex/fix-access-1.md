Ты исправляешь замечания приёмки сервиса `access` (worktree `feat/access`, текущий каталог — его корень).

Функционально сервис принят: 22/22 приёмочных теста. Осталось два пункта.

## 1. `/openapi.json` отключён

В `services/access/app/main.py`:
```python
app = FastAPI(..., docs_url=None, redoc_url=None, openapi_url=None)
```
Из-за `openapi_url=None` нельзя сверить реализацию с контрактом (проверка
`scripts/check_contract_surface.py` получает 404).

Убери `openapi_url=None` (оставь дефолт). `docs_url`/`redoc_url` можно оставить `None` —
Swagger-UI не нужен. Поведение API не меняется.

## 2. Ruff

`python -m ruff check app tests` (из `services/access`) даёт 39 нарушений. Приведи к нулю.
Используй `--fix` где безопасно; остальное — вручную. Поведение не менять.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять коды ошибок, формат ответов, схему БД.

## Проверка

```powershell
cd services/access
& ..\..\.venv\Scripts\python.exe -m ruff check app tests
```

Запуск сервиса и pytest не требуется (их прогонит лид).

## Отчёт

Кратко: что изменил, вывод ruff, изменился ли `/openapi.json`.
