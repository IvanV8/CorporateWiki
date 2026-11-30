# Gateway

FastAPI BFF, порт **8080**. База SQL и миграции не нужны: gateway владеет только
сессионными данными и лимитами в Redis. Доменные операции выполняют апстримы.

## Запуск

Из `services/gateway` (Python 3.12):

```powershell
python -m pip install --keyring-provider disabled -e '.[dev]'
$env:OIDC_ENABLED='false'
$env:DEV_USERS='admin:admin:admin;reader:reader:viewer'
$env:ACT_KEYS='{"key-id":"-----BEGIN PUBLIC KEY-----\n...\n-----END PUBLIC KEY-----"}'
$env:ALLOWED_ORIGINS='["https://consultant.corp.local","http://localhost:3000"]'
python -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```

Пароли в примере предназначены только для dev. `DEV_USERS` не имеет значения по
умолчанию; несколько ролей отделяются запятыми, пользователи — точкой с запятой.
Идентификатор локального пользователя — его username; он должен существовать в access.
Роли DEV_USERS описывают локальный профиль. Допуск к доменным маршрутам определяется
исключительно ролями подписанного access act-токена.

Cookie всегда Secure: для браузера нужен HTTPS reverse proxy. Пример curl предполагает
локальный доверенный сертификат и DNS/hosts для `consultant.corp.local`:

```sh
curl -c cookies.txt -H 'Origin: https://consultant.corp.local' -H 'Content-Type: application/json' --data '{"username":"admin","password":"admin"}' https://consultant.corp.local/v1/auth/login
curl -b cookies.txt https://consultant.corp.local/v1/me
curl -b cookies.txt -N https://consultant.corp.local/v1/sessions/example/events
curl -b cookies.txt -c cookies.txt -X POST -H 'Origin: https://consultant.corp.local' https://consultant.corp.local/v1/auth/refresh
curl -b cookies.txt -X POST -H 'Origin: https://consultant.corp.local' https://consultant.corp.local/v1/auth/logout
```

Создающие доменные POST передают `Idempotency-Key` апстриму; дедупликацией владеет
доменный сервис. Gateway не реализует доменную идемпотентность и не публикует события.

## Настройки

Все настройки берутся из env. Значения localhost — только dev:

| Переменная | Значение по умолчанию / назначение |
|---|---|
| `ENV` | `dev`; вне dev локальный вход запрещён и нужны OIDC и ACT_KEYS |
| `REDIS_URL` | `redis://localhost:6379/0` |
| `ACCESS_URL` | `http://localhost:8081` |
| `DOCUMENTS_URL` | `http://localhost:8082` |
| `CHAT_URL` | `http://localhost:8083` |
| `INGEST_URL` | `http://localhost:8085` |
| `AUDIT_URL` | `http://localhost:8087` |
| `MODELS_URL` | `http://localhost:8086`; публичного маршрута к models нет |
| `OIDC_ENABLED` | `false` для dev |
| `DEV_USERS` | пусто; dev-only `login:password:role1,role2;...` |
| `AUTH_DEV_MODE` | `false`; при `true` добавляет `X-Dev-Gateway: gateway` при выпуске act-токена в access |
| `ALLOWED_ORIGINS` | JSON-массив; Origin обязателен для POST/PUT/PATCH/DELETE |
| `ACT_KEYS` | JSON-карта `kid -> PEM`, публичные Ed25519-ключи access |
| `OIDC_ISSUER` | URL корпоративного IdP с discovery |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | идентификатор и секрет клиента IdP |
| `OIDC_REDIRECT_URI` | `https://consultant.corp.local/v1/auth/callback` |
| `ACCESS_CLIENT_CERT`, `ACCESS_CLIENT_KEY` | пути к клиентскому TLS-сертификату и ключу |
| `INTERNAL_CA` | путь к PEM CA; иначе системные доверенные CA |
| `SESSION_TTL`, `REFRESH_TTL` | 28800 с / 2592000 с |
| `UPSTREAM_RETRY_AFTER` | 3 с |
| `LOG_LEVEL` | `INFO` |

Для production используются HTTPS к access и корпоративному IdP. TLS-контекст проверяет
сертификаты, при настройке предъявляет клиентский сертификат. HTTP_PROXY из env игнорируется.
JWT IdP проверяется по JWKS (RS256, issuer, audience, exp, nonce), metadata/JWKS кэшируются
10 минут. Authorization Code использует PKCE S256 и одноразовый state (Redis, 10 минут),
привязанный к браузеру отдельной HttpOnly cookie. Возврат разрешён только на локальный путь.

## Сессия, act-токен и маршруты

`__Host-dsh_at` содержит случайный sid (32 случайных байта), профиль и токены находятся
в `session:{sid}` (8 часов). Дополнительная Secure/HttpOnly cookie `__Host-dsh_rt` содержит
случайный refresh handle; `refresh:{handle}` живёт 30 дней. `session_refresh:{sid}` связывает
сессию с refresh handle. Refresh атомарно потребляет handle через GETDEL, отзывает старую
сессию и создаёт новую пару. При OIDC обновляет токены IdP. Logout удаляет обе Redis-записи
и локальный act-кэш пользователя; удалённая сессия IdP остаётся под управлением IdP.
Redis недоступен — сессионные операции fail closed с 503.

Gateway отправляет `POST access /v1/tokens:act` с `subject`, `aud=consultant-internal`,
`session_id`. Только при `AUTH_DEV_MODE=true` этот запрос содержит заголовок
`X-Dev-Gateway: gateway` для dev-идентификации в access. При `AUTH_DEV_MODE=false`
заголовок не отправляется. Подпись EdDSA, audience, exp и subject проверяются с ACT_KEYS. Ключ
`act:{sub}` живёт максимум 45 секунд, но меньше остаточного срока токена. Внутри процесса
одновременные промахи кэша одного пользователя сериализуются. Не требуется и не принимается
доверие к присланным браузером X-Act-Token / X-Dev-User. Пользовательский JWT, cookie и
Authorization не передаются доменным сервисам.
Перед доменными мутациями дополнительно проверяется readiness access: даже действующий
кэш act-токена не разрешает запись при недоступности access (fail closed по архитектуре §9).

`app/public-api.yaml` — точная поставляемая копия публичного контракта; `x-routes` загружается
из неё при старте. При обновлении контракта лид синхронизирует копию. Сопоставление префикса
учитывает границу сегмента. Неизвестные пути и `/internal/**` получают 404 до любых вызовов.
Роли `all` либо `read`/`write` сопоставляются с claims.roles act-токена до доменного вызова;
достаточно одной разрешённой роли. Отсутствие политики роли не добавляет ограничений gateway.

Лимиты: Redis Lua token bucket с серверным временем, rps/burst/per из x-routes. Burst —
размер полной корзины: при rps=20 и burst=40 мгновенно допускается до 40 запросов.
При отказе Redis используется локальная корзина с четвертью скорости и burst, минимум 1.
Сессии при этом не переносятся в память; доступ с невалидируемой сессией закрывается.

SSE выдаёт сырые чанки через StreamingResponse, X-Accel-Buffering=no и Cache-Control=no-cache,
no-transform. Применяются idle timeout и общий timeout из x-routes, закрытие апстрима в finally
защищено от отмены. После начала SSE таймаут закрывает поток: HTTP-статус уже отправлен.
Непотоковые problem+json сохраняют статус, тело и сквозные заголовки апстрима. Транспортный
отказ до ответа даёт 503 UPSTREAM_UNAVAILABLE с Retry-After.

## Проверки и контейнер

Тесты для лида (из каталога сервиса, интерпретатор .venv репозитория):

```powershell
..\..\.venv\Scripts\python.exe -m pytest tests
```

`/healthz` проверяет живость процесса. `/readyz` проверяет Redis и readiness всех пяти
маршрутизируемых сервисов. `/metrics` — Prometheus; JSON-логи включают trace_id и request_id.

```sh
docker build -t consultant-gateway services/gateway
docker run --rm --env-file gateway.env -p 8080:8080 consultant-gateway
```

Интеграционную проверку реального SSE disconnect/первых чанков, OIDC с корпоративным IdP
и сборку Docker должен выполнить лид: в рамках реализации тесты и контейнер не запускались.
