Две правки сервиса `gateway` (worktree `feat/gateway`, текущий каталог — его корень).

## 1. dev-идентичность при выпуске act-токена

`access` теперь принимает заголовок `X-Dev-Gateway: <name>` (только при `AUTH_DEV_MODE=true`).
Добавь в клиент `access` отправку `X-Dev-Gateway: gateway`, но **только** когда
`AUTH_DEV_MODE=true`. При `AUTH_DEV_MODE=false` заголовок не отправлять.
Задокументируй в README.

## 2. Ruff

`python -m ruff check app tests` (из `services/gateway`) даёт 16 нарушений.
Приведи к нулю. Проверяй именно так:

```powershell
cd services/gateway
& ..\..\.venv\Scripts\python.exe -m ruff check app tests
```

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять формат ошибок, cookie, маршруты.

## Отчёт

Что изменил, вывод ruff.
