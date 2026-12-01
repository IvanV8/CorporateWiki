Исправление сервиса `gateway` (worktree `feat/gateway`, текущий каталог — его корень).

## Проблема (найдена при запуске UI)

Веб-приложение открыто на `http://localhost:3000`, API — `http://localhost:8080`.
Это разные origin, поэтому браузер шлёт preflight:

```
OPTIONS /v1/me
Origin: http://localhost:3000
Access-Control-Request-Method: GET
```

Сейчас gateway отвечает **401 Unauthorized** — preflight уходит в auth-проверку и падает,
поэтому fetch с `credentials: 'include'` из браузера не проходит.

`ALLOWED_ORIGINS` уже содержит `http://localhost:3000`.

## Что сделать

1. Добавить CORS-обработку **до** аутентификации:
   - `OPTIONS` на любой известный маршрут → `204` с заголовками
     `Access-Control-Allow-Origin: <origin из ALLOWED_ORIGINS>`,
     `Access-Control-Allow-Credentials: true`,
     `Access-Control-Allow-Methods: GET, POST, PUT, PATCH, DELETE, OPTIONS`,
     `Access-Control-Allow-Headers: Content-Type, Idempotency-Key, X-Request-Id`,
     `Access-Control-Max-Age: 600`.
2. На обычные ответы добавлять `Access-Control-Allow-Origin` (только для origin из whitelist)
   и `Access-Control-Allow-Credentials: true`.
3. Origin вне whitelist — не добавлять заголовки (и на preflight вернуть 403).
4. Не ломать существующую CSRF-проверку мутирующих запросов.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Ослаблять auth: обычные запросы без cookie по-прежнему 401.

## Проверка

Запускать тесты не требуется. Сверься сам: preflight обрабатывается до auth,
заголовки формируются из `ALLOWED_ORIGINS`, для чужого origin — 403.

## Отчёт

Что добавил, в каком порядке выполняется middleware, как проверяется origin.
