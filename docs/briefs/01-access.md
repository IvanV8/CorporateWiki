# Сервис: access

**Волна:** 1 · **Контракт:** [`contracts/openapi/access-service.yaml`](../../contracts/openapi/access-service.yaml)
**События:** `access.policy.changed.v1` · **Правила:** [`AGENTS.md`](../../AGENTS.md)

## Задача

Сервис прав: пользователи, роли, пространства, членство и выпуск **act-токенов**.
Он — единственный источник правды о том, кто что видит. Все остальные сервисы
доверяют только подписанному им токену и не имеют собственных таблиц прав.

Результат: gateway может выпустить токен, доменный сервис — проверить его офлайн,
а изменение членства немедленно отражается в новых токенах.

## Прочитать

- `ARCHITECTURE.md` §5 (каталог), §9 (аутентификация и авторизация), §10 (владение данными).

## API

| Метод | Путь | Примечание |
|---|---|---|
| GET | `/healthz`, `/readyz` | liveness / readiness (проверяет БД) |
| GET | `/v1/me` | профиль + эффективные роли/пространства |
| POST | `/v1/tokens:act` | выпуск act-токена; вызывается только gateway (mTLS) |
| POST | `/v1/authorize` | точечное решение по действию |
| GET/POST | `/v1/spaces` | список (с ACL-фильтром) и создание (admin) |
| GET/PUT | `/v1/spaces/{spaceId}/members` | членство, только admin |
| GET | `/internal/v1/principals/{userId}/scope` | эффективный scope, внутренний |
| POST | `/internal/dev/users` | **только dev**: сидирование пользователя для тестов |

**Dev-seed** (согласован лидом, в публичный контракт не входит): `POST /internal/dev/users`
`{id, email, display_name, roles[], spaces[]}` → 201, идемпотентно по `id` (повтор — 200).
Работает только при `ENV=dev`; при любом другом `ENV` — 404. Без него приёмочные тесты
не могут создать фикстуры, а придумывать «магическую» регистрацию в проде нельзя.

## Данные (БД `access`)

```
users(id, email unique, display_name, is_active, created_at)
user_roles(user_id, role, space_id nullable)        -- роль admin глобальная (space_id NULL)
spaces(id, slug unique, title, acl_policy, created_at)
space_members(space_id, user_id, role, added_at)     -- PK (space_id, user_id)
signing_keys(kid, alg, public_pem, private_pem, active, created_at)
policy_state(id smallint PK, version bigint)         -- одна строка, оптимистичная блокировка
outbox(id, event_type, payload jsonb, created_at, published_at)
consumed_events(event_id PK, consumed_at)
```

Индексы: `space_members(user_id)`, `user_roles(user_id)`, `outbox(published_at) WHERE published_at IS NULL`.

## Логика

**Состав act-токена** (JWT, EdDSA/Ed25519, `kid` в заголовке):

```json
{ "iss": "access", "aud": "documents", "sub": "<userId>",
  "roles": ["viewer"], "spaces": ["hr","it"], "sid": "<sessionId>",
  "jti": "<ulid>", "iat": 1732891200, "exp": 1732891260 }
```

- `spaces` — **эффективный** scope: членство в `space_members` **плюс** все пространства
  с `acl_policy = all_employees`.
- TTL 60 с (15…120 по запросу). Ключ подписи — активный `signing_keys`; публичная часть
  раздаётся потребителям через env `ACT_KEYS` (JSON `{kid: public_pem}`), чтобы не
  вводить новый эндпоинт. Ротация: два активных ключа, старый остаётся в `ACT_KEYS`.
- `aud` обязателен и проверяется потребителем; выпускать токен с `aud`, которого нет
  в enum контракта, нельзя.

**Матрица прав** (реализовать таблицей, параметризованный тест на каждую ячейку):

| Действие | viewer | editor | admin |
|---|---|---|---|
| `document.read` | + | + | + |
| `document.write` | − | + | + |
| `document.delete` | − | − | + |
| `space.manage` | − | − | + |
| `chat.ask` | + | + | + |
| `audit.read` | − | − | + |
| `index.admin` | − | − | + |

Правило: действие разрешено, если роль есть **и** ресурс попадает в эффективный scope
(для `global` — только admin).

**Инварианты:**
- `policy_state.version` увеличивается в той же транзакции, что и изменение членства;
  событие `access.policy.changed.v1` пишется в outbox там же.
- `fail-closed`: если БД недоступна — 503, а не «разрешить».
- Кэш эффективного scope в Redis: ключ `scope:{sub}:{version}`, TTL 60 с; при изменении
  версии старые ключи не читаются (версия в ключе), новые выпуски токенов используют новую.

## Зависимости и моки

| Зависимость | Как обойтись |
|---|---|
| IdP / пароли | Вне рамок: аутентификацию пользователя делает gateway/IdP, сюда приходит доверенный `sub` |
| Redis | В dev-режиме допустим in-memory кэш за интерфейсом `ScopeCache` |
| Потребители act-токена | Не нужны: проверяй собственный токен своим публичным ключом в тесте |

## Критерии приёмки

1. `POST /v1/tokens:act` возвращает JWT, который проверяется публичным ключом из
   `ACT_KEYS`, `aud` совпадает, `exp - iat ≈ 60`, `spaces` содержит и членство, и
   `all_employees`-пространства.
2. Токен, подписанный чужим ключом или с истёкшим `exp`, отклоняется (тест на валидаторе).
3. `viewer` получает 403 на `POST /v1/spaces`; `admin` — 201.
4. `GET /v1/spaces` возвращает только пространства из scope; чужое пространство
   отсутствует и по прямому `GET /v1/spaces/{id}` даёт 404.
5. Добавление участника: `policy_state.version` +1, в outbox ровно одно событие,
   повторная вставка того же участника не создаёт дубль и не плодит события.
6. `POST /v1/authorize` для всех ячеек матрицы (parametrized, ≥ 21 кейс).
7. При остановленной БД `/readyz` → 503, `/v1/authorize` → 503 (не 200).
8. `GET /internal/v1/principals/{id}/scope` не маршрутизируется gateway (проверяется в G1).
9. `POST /internal/dev/users` при `ENV=prod` → 404; при `ENV=dev` повторный вызов того же
   `id` → 200 и не создаёт дубль.

## Вне рамок

OIDC-флоу, пароли, MFA, UI управления правами, мультитенантность.

## Вопросы лиду

Нет — все решения зафиксированы выше.
