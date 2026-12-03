# Access service

Пользователи, роли, эффективный scope, решения авторизации и Ed25519 act-токены.
Сервис обращается только к своей PostgreSQL БД `access`, локальным Redis и NATS.
Пароли пользователей не хранятся. Публичный контракт не изменён.

## Запуск

Из корня репозитория установите сервис в существующую `.venv`:

```powershell
.venv\Scripts\python.exe -m pip install --keyring-provider disabled -e "services/access[dev]"
$env:ENV = "dev"
$env:DATABASE_URL = "postgresql+asyncpg://consultant:consultant@localhost:5432/access"
$env:AUTH_DEV_MODE = "true"
$env:SCOPE_CACHE_BACKEND = "memory"
.venv\Scripts\python.exe -m alembic -c services/access/alembic.ini upgrade head
```

Затем из `services/access` запустите `..\..\.venv\Scripts\python.exe -m app.server`.
Порт — 8081. Повторный `alembic upgrade head` ничего не меняет. Миграция создаёт
таблицы внутри существующей пустой БД `access`; саму БД создаёт инфраструктура.
Контейнер: `docker build -t consultant-access services/access`.
Миграцию нужно выполнить отдельным шагом перед запуском контейнера.
`deploy/**` в этой ветке не меняется; блок compose добавляет лид.

## Переменные окружения

| Переменная | Назначение |
|---|---|
| `ENV` | `dev` по умолчанию; любое другое значение скрывает dev-seed |
| `DATABASE_URL` | asyncpg URL строго БД `access`; вне dev обязателен |
| `AUTH_DEV_MODE` | По умолчанию `false`; разрешает `X-Dev-User: id:roles:spaces` и `X-Dev-Gateway: name` |
| `ACT_KEYS` | JSON `{kid: public_pem}` с публичными ключами Ed25519 |
| `ACT_PRIVATE_KEYS` | JSON `{kid: private_pem}`; ключи только из env |
| `ACT_SIGNING_KID` | Ключ для новых подписей; должен присутствовать в обеих картах |
| `ACT_AUDIENCE` | Только `consultant-internal` |
| `REDIS_URL` | По умолчанию dev URL `redis://localhost:6379/0` |
| `SCOPE_CACHE_BACKEND` | `redis` по умолчанию, `memory` разрешён только в dev |
| `NATS_URL` | По умолчанию dev URL `nats://localhost:4222` |
| `NATS_STREAM` | Общий JetStream stream, по умолчанию `CONSULTANT` |
| `RELAY_ENABLED` | По умолчанию `true`; включает relay и consumer |
| `RELAY_INTERVAL_SECONDS` | Интервал relay, по умолчанию 1 с |
| `GATEWAY_IDENTITIES` | JSON SAN DNS/URI имён gateway, по умолчанию `["gateway"]` |
| `TLS_CERT_FILE`, `TLS_KEY_FILE`, `TLS_CA_FILE` | Файлы TLS; вне dev обязательны все три |
| `HEALTHCHECK_HOST` | Имя в сертификате сервера, по умолчанию `localhost` |
| `HEALTHCHECK_CERT_FILE`, `HEALTHCHECK_KEY_FILE` | Клиентский сертификат healthcheck; fallback на серверный, если тот допускает clientAuth |
| `LOG_LEVEL` | По умолчанию `INFO` |

PEM в JSON задаётся с экранированными переводами строк `\n`. Секреты и `.env`
не добавляются в Git. Dev URL с учётными данными предназначен только для dev.
В production явно задайте локальные адреса инфраструктуры.
Приватные PEM никогда не записываются в БД; `signing_keys.private_pem` остаётся NULL.
При первом выпуске регистрируется публичная метаинформация выбранного ключа.
Если запись ключа уже существует с `active=false`, выпуск отклоняется с 503.

При ротации добавьте новую пару в env, сохраните старый публичный ключ в `ACT_KEYS`,
переключите `ACT_SIGNING_KID`. Все экземпляры должны использовать согласованную
конфигурацию; старый публичный ключ можно убрать после истечения старых токенов.
Автоматическая генерация секретного ключа отсутствует.

`app.server` проверяет клиентские сертификаты через доверенный CA и передаёт SAN
непосредственно в ASGI scope. Только SAN из `GATEWAY_IDENTITIES` разрешает выпуск
токена. HTTP-заголовки с именем клиента не используются как доказательство mTLS.
Обычный запуск через `uvicorn app.main:app` не передаёт TLS identity и не подходит
для production выпуска токенов. В dev выпуск разрешён с dev-идентичностью admin,
которая дополнительно проверяется в БД. mTLS во внешнем gateway не заменяет mTLS
соединение до access.

Только для dev при `AUTH_DEV_MODE=true` можно передать `X-Dev-Gateway: gateway`
в `POST /v1/tokens:act` вместо mTLS. Имя должно входить в `GATEWAY_IDENTITIES`;
заголовок считается доверенной сервисной идентичностью и не требует dev-admin.
При `AUTH_DEV_MODE=false` заголовок полностью игнорируется и не даёт доступа
ни к одному эндпоинту. Без заголовка действуют прежние проверки.
Пользователь из `subject` должен существовать: неизвестный `subject` возвращает 404.
В dev пользователя предварительно создаёт `/internal/dev/users`.

## Три примера curl (dev)

Ключи должны быть настроены заранее. Следующие команды выполняются по порядку:

```bash
curl -i http://localhost:8081/internal/dev/users -H 'Content-Type: application/json' \
  -d '{"id":"admin-1","email":"admin@example.test","display_name":"Admin","roles":["admin"],"spaces":["hr"]}'
```

```bash
curl -i http://localhost:8081/v1/tokens:act -H 'Content-Type: application/json' \
  -H 'X-Dev-Gateway: gateway' \
  -d '{"subject":"admin-1","session_id":"session-1","aud":"consultant-internal","ttl_seconds":60}'
```

```bash
curl -i http://localhost:8081/v1/spaces -H 'Content-Type: application/json' \
  -H 'X-Dev-User: admin-1:admin:hr' -H 'Idempotency-Key: create-finance-1' \
  -d '{"slug":"finance","title":"Finance","acl_policy":"space_members"}'
```

Для обычных запросов можно передавать полученный JWT в `X-Act-Token` либо
`Authorization: Bearer ...`. В production выпуск требует сертификат gateway,
например параметры curl `--cacert ... --cert ... --key ...` вместо dev-заголовка.
Dev-seed возвращает 201 при первом запросе и 200 при повторном id; изменение
ролей/членства при повторном запросе обновляет политику, точный повтор её не меняет.
Вне `ENV=dev` маршрут всегда возвращает RFC 7807 404.

## Семантика и наблюдаемость

Список пространств пересекает scope подписанного токена с актуальным scope БД
в SQL. Эффективный scope — членство плюс `all_employees`. Глобальный admin не
получает чужие пространства автоматически; при создании пространства становится
его участником. Просмотр и изменение членства требуют глобального admin и
пространства в scope. Пространственные роли не дают глобальных прав и не
расширяют права на другое пространство в `/v1/authorize`.
Запрос authorize для другого пользователя требует глобального admin.

`Idempotency-Key` поддерживается при создании пространства: повтор возвращает
сохранённый 201, другое тело с тем же ключом — 409. Если заголовок отсутствует,
естественным ключом служит уникальный slug. Выпуск JWT не создаёт доменную сущность;
каждый выпуск получает новый `jti`. PUT членства и dev-seed идемпотентны по своим id.

Изменение членства, увеличение `policy_state.version` и запись CloudEvent в outbox
коммитятся вместе до отправки HTTP успеха. Точный повтор PUT не создаёт события.
Ключ кэша `scope:{sub}:{version}`, TTL 60 с; БД проверяется и при попадании в кэш.
Ошибки Redis превращаются в чтение из БД. Отказ БД возвращает 503.

Relay использует JetStream PubAck и стабильный `Nats-Msg-Id`, повторяет публикацию
до пяти раз с backoff. После пятой ошибки переносит запись в `dead_letters`,
оставляет `published_at` пустым и исключает запись из последующих попыток.
Все события идут в единый stream `CONSULTANT`, имя берётся из
`settings.nats_stream` (переменная окружения `NATS_STREAM`). Инфраструктура создаёт
stream и настраивает его subjects. Для access нужны:

- `access.policy.changed.v1` — публикация изменений политики через outbox;
- `access.user.changed.v1` — публикация изменений ролей и членства через outbox;
- `documents.deleted.v1` — получение событий удаления документов.

Сервис не создаёт stream. Если он отсутствует, relay пишет warning
`outbox_stream_missing` и повторяет проверку через `RELAY_INTERVAL_SECONDS`.
События остаются в outbox без увеличения счётчика попыток; после появления stream
relay продолжает публикацию с прежним subject `access.policy.changed.v1`.

Consumer выполняет transactional `INSERT ON CONFLICT DO NOTHING` по CloudEvent id
и подтверждает сообщение после commit; ошибки также идут в DLQ после пяти доставок.
В текущей схеме нет ссылок ACL на отдельные документы, поэтому document-deletion
после дедупликации не требует доменных изменений.

`GET /healthz` проверяет процесс, `/readyz` проверяет БД и строку policy state.
`GET /metrics` публикует HTTP counters/histograms, успешные публикации и DLQ.
JSON-логи содержат `trace_id`; ответ содержит `X-Trace-Id`. Ошибки имеют
`application/problem+json` и стабильные `code`. У `Problem.code` в OpenAPI нет enum.
`/docs`, `/redoc`, `/openapi.json` и неописанный `GET /v1/spaces/{id}` отключены/отсутствуют.
Разрешённые дополнения к контракту — только `/metrics` и dev-seed.

## Управление пользователями (B2)

Три операции доступны только глобальному admin: `GET /v1/users`,
`GET /v1/users/{userId}`, `PATCH /v1/users/{userId}`. Проверяется admin
как в токене, так и в актуальной БД; отказ — 403 `ADMIN_REQUIRED`.
Неизвестный пользователь — 404 `USER_NOT_FOUND`.

Список принимает `q` (регистронезависимая буквальная подстрока имени/email,
до 200 символов), `role`, `space_id`, `limit` (1–200, по умолчанию 50),
`cursor`. Фильтры объединяются через AND внутри SQL. Сортировка возрастающая
по `(created_at, id)`, cursor — base64url JSON с последней парой. Запрос
читает `limit + 1` строку, чтобы определить наличие следующей страницы.
В последней странице `next_cursor` отсутствует; пустая выдача — `items: []`.
Неверный cursor возвращает 422 `VALIDATION_ERROR`. Роли берутся только
из `user_roles`, пространства — только из `space_members`, без добавления
эффективных `all_employees`-пространств.

PATCH заменяет указанные наборы; пропущенный набор сохраняется, `[]` очищает.
Дубли удаляются. Неизвестная роль или пространство — 422 `VALIDATION_ERROR`.
Существующие членства сохраняют свою пространственную роль и дату добавления,
новые получают `viewer`. Удаление собственного admin запрещено с 409
`SELF_DEMOTION`, включая совмещённое изменение пространств.
Проверка прав после блокировки `policy_state` и замена наборов выполняются
в одной транзакции. При фактическом изменении повышается версия политики,
в outbox записываются `access.policy.changed.v1` и `access.user.changed.v1`.
Второе событие содержит `actor`, `user_id`, `changed_fields`; точный повтор
PATCH не меняет версию и не создаёт события.

```bash
curl 'http://localhost:8081/v1/users?role=viewer&limit=20' \
  -H 'X-Dev-User: admin-1:admin:hr'
curl -X PATCH http://localhost:8081/v1/users/alice \
  -H 'Content-Type: application/json' -H 'X-Dev-User: admin-1:admin:hr' \
  -d '{"roles":["editor"],"spaces":["hr"]}'
```

Ограничение отзыва токенов: существующая версия политики инвалидирует кэш
scope для новых выпусков, но JWT и его офлайн-валидатор не имеют эпохи отзыва.
Уже выданный JWT остаётся криптографически действительным до `exp`
(обычно 60 с, максимум 120 с). Админские операции access дополнительно
проверяют актуальный глобальный admin в БД и отклоняют пониженного пользователя
даже со старым токеном. Для немедленного отзыва во всех сервисах потребуется
согласованный механизм проверки эпохи у потребителей.

## Проверка лидом

В этой песочнице сервис, Python и pytest не запускались по заданию.
Подготовленные команды (из `services/access`):

```powershell
..\..\.venv\Scripts\python.exe -m pytest tests/test_policy.py tests/test_tokens.py tests/test_api.py tests/test_cache.py tests/test_inventory.py -q
$env:ACCESS_TEST_DATABASE_URL = "postgresql+asyncpg://consultant:consultant@localhost:5432/access"
..\..\.venv\Scripts\python.exe -m pytest tests -q --cov=app.domain --cov-report=term-missing --cov-fail-under=70
```

DB-тесты требуют PostgreSQL и явный `ACCESS_TEST_DATABASE_URL`; без него пропускаются.
Каждый тест создаёт отдельную временную схему внутри БД `access`, применяет Alembic
на пустую схему дважды и удаляет только свою схему после теста.
Для схемной проверки OpenAPI `test_contract.py` использует PyYAML/jsonschema из
приёмочного окружения лида; при их отсутствии эти проверки пропускаются.
Они не добавлены в зависимости сервиса сверх согласованного стека.

Подготовлены 21 ячейка unit-матрицы и 21 API-кейс матрицы, ACL, JWT/ротация,
ошибки 401/403/404/422, отключённый dev bypass, dev-seed вне dev,
идемпотентность, атомарный rollback, инвалидация кэша, повторная доставка,
relay/DLQ и проверки ответов по исходному OpenAPI.
Реальный запуск Docker, интеграция с NATS/TLS и порог покрытия требуют проверки
лидом. Контракты, общие документы, другие сервисы и deploy не изменены.
