# Сервис: gateway

**Волна:** 2 · **Контракт:** [`contracts/openapi/gateway-public.yaml`](../../contracts/openapi/gateway-public.yaml)
**Правила:** [`AGENTS.md`](../../AGENTS.md)

## Задача

Публичная точка входа: OIDC-вход, сессионные cookie, выпуск act-токенов, rate limit,
маршрутизация по таблице `x-routes`, проксирование SSE без буферизации, единый формат
ошибок. Бизнес-логики нет.

Результат: браузер общается только с gateway; доменные сервисы недоступны извне;
потоковый ответ чата доходит до клиента чанк за чанком.

Реализация — **BFF на FastAPI** (не Envoy): один процесс, тестируется как обычный сервис.
Envoy/Nginx — точка роста при масштабировании, контракт при этом не меняется.

## Прочитать

- `ARCHITECTURE.md` §4, §7.1, §9, §12.
- Свой контракт (включая `x-routes`) + `access-service.yaml` (только `/v1/tokens:act`).

## API

| Метод | Путь | Примечание |
|---|---|---|
| GET | `/v1/auth/oidc/authorize` | 302 на IdP, PKCE + state в Redis |
| GET | `/v1/auth/callback` | обмен кода, установка cookie |
| POST | `/v1/auth/login` | только при `OIDC_ENABLED=false` |
| POST | `/v1/auth/refresh`, `/v1/auth/logout` | ротация refresh, отзыв |
| GET | `/v1/me` | прокси в access |
| `*` | `/v1/documents/**`, `/v1/sessions/**`, `/v1/jobs/**`, `/v1/reindex`, `/v1/audit/**` | по `x-routes` |
| GET | `/healthz`, `/readyz`, `/metrics` | |

## Данные

Своей БД нет. Redis:
`session:{sid}` (TTL 8 ч), `refresh:{sid}` (TTL 30 дней), `oauth_state:{state}` (TTL 10 мин),
`rl:{route}:{user}:{window}`, `act:{sub}` (кэш act-токена, TTL 45 с).

## Логика

- **Сессия:** cookie `__Host-dsh_at` = opaque `sid` (не JWT), `HttpOnly; Secure; SameSite=Lax`.
  Профиль и токены — в Redis, БД не нужна. Logout удаляет `sid` и refresh.
- **Act-токен:** `POST access /v1/tokens:act` с `sub` из сессии, `aud="consultant-internal"`;
  кэш на 45 с по `sub`; заголовок `X-Act-Token` добавляется к каждому апстрим-запросу.
- **Маршруты:** таблица из `x-routes` — единственный источник. Неизвестный путь → 404,
  `/internal/**` → 404 всегда (тест).
- **Роли:** если у маршрута указаны `roles`, gateway проверяет роль из act-токена до вызова
  и возвращает 403 (сервис проверит повторно — defense in depth).
- **Rate limit:** token bucket в Redis по ключу из `x-routes`; при недоступности Redis —
  консервативный локальный лимит (не «без лимита»).
- **SSE:** `StreamingResponse` с `media_type="text/event-stream"`, без буферизации,
  проброс `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`;
  отключение клиента → отмена апстрим-запроса; idle-timeout по `x-routes`.
- **Ошибки:** ответы апстрима `application/problem+json` проксируются как есть;
  недоступный апстрим → 503 `UPSTREAM_UNAVAILABLE` + `Retry-After`.
- **Заголовки:** генерировать `X-Request-Id` (если нет), пробрасывать `traceparent`.
- **CSRF:** мутирующие запросы требуют `Origin` из whitelist; cookie `SameSite=Lax`
  достаточно для MVP, но проверка Origin обязательна.

## Зависимости и моки

| Зависимость | Как обойтись |
|---|---|
| IdP (Keycloak) | `OIDC_ENABLED=false` + `/v1/auth/login` с dev-пользователями из env |
| access | нужен живой (волна 1); для тестов — фейк-сервер на respx/`httpx.MockTransport` |
| доменные сервисы | для тестов маршрутизации — фейковые апстримы (`httpbin`-подобный) |
| Redis | обязателен; для unit — `fakeredis` |

## Критерии приёмки

1. Без cookie `/v1/documents` → 401 `UNAUTHENTICATED` (не редирект на HTML).
2. `/internal/v1/anything` → 404 из внешнего контура, при этом прямой вызов сервиса работает.
3. `viewer` на `POST /v1/documents` → 403, и апстрим не вызывается (проверить счётчиком).
4. SSE: первый `event: delta` приходит < 2 с, чанки не склеены в один; обрыв клиента
   фиксируется в логах, апстрим-запрос отменён.
5. Rate limit: 21-й запрос в секунду на маршрут с `rps: 20` → 429 + `Retry-After`.
6. Апстрим лежит → 503 `UPSTREAM_UNAVAILABLE`, gateway остаётся живым (`/healthz` 200).
7. `POST` с чужим `Origin` → 403 `CSRF_ORIGIN_MISMATCH`.
8. Act-токен кэшируется: 10 запросов → ≤ 2 вызова `/v1/tokens:act` (кэш 45 с).

## Вне рамок

UI, бизнес-логика, кэширование контента, WAF, mTLS-терминация в кластере.

## Вопросы лиду

Нет. Замена Envoy на BFF согласована: контракт и таблица маршрутов не меняются.
