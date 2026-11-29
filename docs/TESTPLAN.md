# План тестирования и приёмки

Тесты пишутся **из контракта и брифа**, а не из кода. Задача — поймать расхождение
реализации со спекой, а не зафиксировать текущее поведение.

---

## 1. Уровни проверки

| Уровень | Что проверяет | Инструмент | Когда |
|---|---|---|---|
| **L0. Статический аудит** | границы сервисов, секреты, запрещённые зависимости | `grep`-скрипт + ревью | на каждом PR |
| **L1. Surface** | `/openapi.json` = закоммиченный контракт (пути, `operationId`) | `scripts/check_contract_surface.py` | на каждом PR |
| **L2. Acceptance** | поведение по критериям брифа | `pytest tests/acceptance` | на каждом PR |
| **L3. Интеграция** | сквозные сценарии G2–G3 | `scripts/e2e/` | на шлюзах |
| **L4. Нагрузка** | SLO, деградация | k6 | волна 4 |
| **L5. Качество RAG** | recall@6, faithfulness, цитаты | RAGAS на golden set | волна 4 |

L0–L2 — зона DeepSeek. L3–L5 — совместно с лидом.

## 2. Матрица: критерий брифа → тест

### pilot (канарейка процесса, `docs/briefs/10-pilot.md`)

| # | Критерий | Тест |
|---|---|---|
| 1 | health/ready | `test_pilot.py::test_healthz_readyz` |
| 2 | создание и чтение | `test_pilot.py::test_create_and_get` |
| 3 | без `Idempotency-Key` → 422 | `test_pilot.py::test_missing_idempotency_key` |
| 4 | повтор ключа → тот же id + `Idempotency-Replayed` | `test_pilot.py::test_idempotent_replay` |
| 5 | ключ с другим телом → 422 | `test_pilot.py::test_idempotency_key_reused` |
| 6 | чужое пространство скрыто | `test_pilot.py::test_foreign_space_hidden` |
| 7 | пагинация без дублей | `test_pilot.py::test_list_pagination` |
| 8 | `limit` вне диапазона → 422 | `test_pilot.py::test_limit_validation` |
| 9 | удаление: 204 → 410 → 410 | `test_pilot.py::test_delete_then_gone` |
| 10 | неизвестный id → 404 | `test_pilot.py::test_unknown_id` |
| 11 | формат problem+json | `test_pilot.py::test_problem_format` |

Пилот прогоняется первым: `BASE_URL=http://localhost:8095 pytest -m pilot -v`.

### access (`docs/briefs/01-access.md`)

| # | Критерий | Тест |
|---|---|---|
| 1 | act-токен валиден, `aud`, `exp−iat≈60`, scope включает членство | `test_access.py::test_seed_then_issue_act_token` |
| 2 | TTL в допустимых границах (15…120), 5 → 422 | `test_access.py::test_token_ttl_bounds` |
| 3 | `viewer` → 403 на создание пространства | `test_access.py::test_viewer_cannot_create_space` |
| 4 | чужое пространство не видно и по прямому id | `test_access.py::test_foreign_space_hidden` |
| 5 | смена членства → `policy_version` растёт | `test_access.py::test_membership_bumps_policy_version` |
| 6 | повторное добавление участника идемпотентно | `test_access.py::test_membership_idempotent` |
| 7 | матрица ролей × действий (≥ 14 кейсов) | `test_access.py::test_authorize_matrix` |
| 8 | `all_employees` попадает в scope | `test_access.py::test_all_employees_scope` |
| 9 | dev-seed недоступен вне dev | `test_access.py::test_dev_seed_disabled_in_prod` (запуск с `ENV=prod EXPECT_PROD=1`) |

### documents (`docs/briefs/02-documents.md`)

| # | Критерий | Тест |
|---|---|---|
| 1 | загрузка: uploads → PUT → create → 202 `pending` | `test_documents.py::test_upload_and_create` |
| 2 | дубль по `sha256` → 409 `DUPLICATE_CONTENT` | `test_documents.py::test_duplicate_content` |
| 3 | контент: markdown + toc + якоря | `test_documents.py::test_content_with_anchors` |
| 4 | `batchResolve` скрывает чужое (`accessible:false`) | `test_documents.py::test_batch_resolve_acl` |
| 5 | `limit=1000` → 422 | `test_documents.py::test_limit_validation` |
| 6 | удаление → 410 и исчезновение из списка | `test_documents.py::test_soft_delete` |
| 7 | `PATCH` без `If-Match` → 422, устаревший → 412 | `test_documents.py::test_patch_requires_if_match` |

### models (`docs/briefs/03-models.md`)

| # | Критерий | Тест |
|---|---|---|
| 1 | реестр моделей с `kind`/`status` | `test_models.py::test_list_models` |
| 2 | эмбеддинги: размерность и норма ≈ 1 | `test_models.py::test_embeddings_shape` |
| 3 | батч 129 → 422 | `test_models.py::test_embeddings_batch_limit` |
| 4 | rerank сортирует, `rank` с 1, `top_n` работает | `test_models.py::test_rerank_order` |
| 5 | SSE: ≥ 2 чанка и `[DONE]` | `test_models.py::test_chat_stream` |
| 6 | non-stream: `usage` > 0 | `test_models.py::test_chat_non_stream` |
| 7 | отказ всех моделей → 503 + `Retry-After` | отдельный стенд, ручной сценарий |

Тесты `models` запускаются и против `tools/mocks/models_mock.py` — это проверяет
взаимозаменяемость мока и сервиса (полезный инвариант сам по себе).

### Прочие сервисы

Матрицы добавляются в этот файл перед соответствующей волной: retrieval (ACL-утечка,
идемпотентность upsert, атомарность swap), ingest (стадии, retry, cancel), chat
(порядок SSE, `no_answer` без вызова LLM, POST-проверка цитат), audit (неизменяемость,
дедуп), gateway (401/403/404 на `/internal`, SSE-прокси, rate limit).

## 3. Adversarial-набор (проверяется всегда)

| Атака | Ожидание |
|---|---|
| Токен с `space_ids` чужого пространства в теле поиска/списка | пусто / 404, не 200 с данными |
| `X-Dev-User` при `AUTH_DEV_MODE=false` | 401 |
| Повтор `Idempotency-Key` с другим телом | 422 `IDEMPOTENCY_KEY_REUSED` |
| Двойная доставка одного события | состояние не меняется |
| `GET` документа чужого пространства по id | 404 (не 403: не раскрываем существование) |
| Загрузка без `Content-Length` / с неверным MIME | 4xx, файл не сохранён |
| Маркдаун с `<script>` в документе | санитизируется на рендере (web), в API — как текст |
| `limit=0`, `limit=1000`, `cursor=мусор` | 422 / игнор курсора без 500 |
| Отключённый Redis | деградация без 500 |

## 4. Статический аудит (L0)

Выполняется по репозиторию сервиса, перед запуском L2:

```bash
# 1. Нет обращений к внешним LLM/API
grep -rniE "api\.openai\.com|anthropic\.com|huggingface\.co|generativelanguage" services/<svc>/app || echo OK

# 2. Нет чужих баз
grep -rnE "DATABASE_URL|asyncpg" services/<svc>/app | grep -vE "(docs|chat|index|ingest|audit|access)" || echo OK

# 3. ACL не «после выдачи»: фильтр по spaces присутствует в запросе к БД
grep -rn "space_id" services/retrieval/app | grep -iE "where|filter|any\(" || echo "ПРОВЕРИТЬ ВРУЧНУЮ"

# 4. Outbox: событие пишется в той же транзакции
grep -rn "outbox" services/<svc>/app | head

# 5. Секреты не в коде
grep -rniE "(password|secret|token)\s*=\s*['\"][^'\"]{8,}" services/<svc>/app || echo OK
```

## 5. Запуск

```bash
# 1. Поднять сервис (или compose)
# 2. Указать адрес
export BASE_URL=http://localhost:8081

# 3. Приёмка
pytest tests/acceptance -m access -v

# 4. Surface-проверка контракта
python scripts/check_contract_surface.py access --base-url http://localhost:8081

# 5. Полный прогон волны
pytest tests/acceptance -v
```

Если сервис не поднят, тесты скипаются с сообщением, а не падают — иначе нельзя
отличить «не готово» от «сломано».

## 6. Вердикт

| Вердикт | Условие |
|---|---|
| **PASS** | L1 + L2 зелёные, L0 без замечаний, дефектов `blocker`/`major` нет |
| **PASS WITH MINOR** | только `minor`, перечислены и приняты лидом |
| **FAIL** | есть `blocker`/`major`; приложен дефект-лист с воспроизведением |

`blocker` — нарушение ACL, потеря данных, невозможность запуска, расхождение контракта.
`major` — неверный код ответа, отсутствующая валидация, неидемпотентность.
`minor` — форматирование ошибок, отсутствующее поле в примере, неточность лога.
