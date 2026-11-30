Ты реализуешь сервис `gateway` (волна 2) в репозитории `consultant`. Текущий каталог — worktree `feat/gateway`.

## Прочитай (только это)

1. `AGENTS.md`.
2. `docs/briefs/06-gateway.md` — твоё ТЗ.
3. `contracts/openapi/gateway-public.yaml` — контракт и таблица маршрутов `x-routes`.
4. `ARCHITECTURE.md` — §4, §7.1, §9, §12.
5. `contracts/openapi/access-service.yaml` — только `/v1/tokens:act`, `/v1/me`.

## Задача

BFF-шлюз на FastAPI (не Envoy): OIDC/локальный вход, сессионные cookie в Redis,
выпуск act-токенов через `access`, маршрутизация по `x-routes`, проксирование SSE
без буферизации, единый формат ошибок, rate limit.

## Обязательно

- Все эндпоинты контракта + `/healthz`, `/readyz`, `/metrics`.
  **`operationId` ровно как в контракте.**
- `/v1/auth/oidc/authorize`, `/v1/auth/callback`, `/v1/auth/login` (при `OIDC_ENABLED=false`),
  `/v1/auth/refresh`, `/v1/auth/logout`, `/v1/me`.
- Cookie `__Host-dsh_at` (opaque `sid`, `HttpOnly`, `Secure`, `SameSite=Lax`),
  профиль и токены — в Redis.
- Act-токен: `POST access /v1/tokens:act` с `aud=consultant-internal`, кэш 45 с по `sub`,
  заголовок `X-Act-Token` к апстримам.
- Маршруты — из `x-routes`: неизвестный путь → 404, `/internal/**` → **404 всегда**.
- Роли из `x-routes`: если роль не подходит — 403 **до** вызова апстрима.
- Rate limit: token bucket в Redis; при недоступности Redis — консервативный локальный.
- SSE: `StreamingResponse`, без буферизации, `X-Accel-Buffering: no`, отмена апстрима
  при обрыве клиента, idle-timeout.
- Ошибки апстрима `application/problem+json` проксируются как есть; недоступный апстрим →
  503 `UPSTREAM_UNAVAILABLE` + `Retry-After`.
- CSRF: мутирующие запросы с чужим `Origin` → 403 `CSRF_ORIGIN_MISMATCH`.
- Генерировать `X-Request-Id`, пробрасывать `traceparent`.
- Dockerfile: `EXPOSE 8080`, слушать **8080**.

## Окружение (dev)

- `REDIS_URL=redis://localhost:6379/0`
- `ACCESS_URL=http://localhost:8081`, `DOCUMENTS_URL=http://localhost:8082`,
  `MODELS_URL=http://localhost:8086`
- `OIDC_ENABLED=false`, `DEV_USERS` — список логин/пароль/роли для локального входа
  (например `admin:admin:admin`), только для dev.

## Проверка

Запускать тесты не требуется (их прогонит лид). Сверься сам: все `operationId` на месте;
`/internal/**` недоступен снаружи; 401/403 отдаются в формате problem+json; SSE-прокси
не буферизует поток.

## Границы

- Не менять `deploy/**`, `contracts/**`, `tests/acceptance/**`, `docs/**`, `ARCHITECTURE.md`.
- Не реализовывать бизнес-логику доменных сервисов.
- Не менять другие сервисы.

## Отчёт

План 10–15 строк, затем код; в конце — отчёт по `AGENTS.md` §10 и явно: как хранится
сессия, как кэшируется act-токен, как проверяются роли из `x-routes`.
