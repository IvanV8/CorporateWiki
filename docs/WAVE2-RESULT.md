# Волна 2: результат

**Дата:** 2026-11-30 · **Исполнитель:** Codex 0.166.0 (`gpt-6.1-sol`) · **Проверял:** DeepSeek (лид)
**Вердикт:** PASS по сервисам · `retrieval`, `ingest`, `gateway` приняты и подняты в compose
**Не сделано:** сквозной шлюз **G2** (upload → index → wiki) — следующий шаг

---

## 1. Метрики

| Сервис | Приёмка | Surface | Ruff | Токены |
|---|---|---|---|---|
| retrieval | 6 passed | 12/12 операций | чисто | 190 775 |
| ingest | 7 passed | 9/9 операций | чисто | 165 009 |
| gateway | 7 passed, 1 skipped | 8/8 операций | чисто | 169 224 |
| access (фикс) | 22 passed, 1 skipped | 10/10 | чисто | — |

Итого ≈ **525 тыс. токенов** на три новых сервиса плюс правки в `access` и `documents`.

## 2. Сколько раундов потребовалось

| Сервис | Раундов | Причина |
|---|---|---|
| retrieval | 3 | `CONTRACT CHANGE REQUEST` (противоречие в контракте) → реализация → openapi+ruff |
| ingest | 3 | `CONTRACT CHANGE REQUEST` (нет `CANCELLED` в схеме) → реализация → ruff |
| gateway | 3 | реализация → openapi+ruff → dev-идентичность для `access` + ruff |

**Половина раундов — следствие моих ошибок в контрактах**, а не работы агентов.

## 3. Найденные противоречия (исправлены лидом)

| ID | Где | Проблема | Исправление |
|---|---|---|---|
| W2-1 | `retrieval-service.yaml` | `rerank.top_n`: `maximum: 20` при `default: 30` | max 100, default 30 |
| W2-2 | `retrieval-service.yaml` | `X-Timeout-Ms` min 50, а бриф требует 503 при значении 1 | min 1 |
| W2-3 | `ingest.failed.v1.json` | бриф требует код `CANCELLED`, в enum его нет | добавлен |

Все три агента остановились и написали `CONTRACT CHANGE REQUEST` вместо того, чтобы
«подогнать» реализацию — процесс сработал ровно как задумано.

## 4. Дефекты, найденные приёмкой

| ID | Сервис | Дефект | Severity | Исправлен |
|---|---|---|---|---|
| W2-4 | retrieval | `/openapi.json` отключён → surface-проверка невозможна | major | да |
| W2-5 | retrieval | ruff: 9 | minor | да |
| W2-6 | ingest | ruff: 41 | minor | да |
| W2-7 | gateway | `/openapi.json` отключён | major | да |
| W2-8 | gateway | ruff: 16 | minor | да |
| W2-9 | gateway | не мог выпустить act-токен: `access` не принимал dev-идентичность | major | да (`X-Dev-Gateway`) |

## 5. Интеграционные разрывы, которые вскрылись

1. **`gateway` → `access`:** в проде вызывающий аутентифицируется mTLS, в dev его нет.
   Добавлен `X-Dev-Gateway` (только `AUTH_DEV_MODE=true`), gateway отправляет его в dev.
2. **`ingest` → `documents`:** внутренний эндпоинт контента требовал сервисного act-токена,
   которого негде взять. Добавлен `X-Dev-Service: ingest` (тоже dev-only).
3. **`retrieval` → `NATS`:** в compose не был задан `NATS_URL`, сервис уходил в localhost
   и не поднимался (healthcheck «starting»). Исправлено.
4. **Токен и пространства:** namespace индекса можно создать только для пространства
   из scope токена — тесты пришлось переписать (это корректное поведение сервиса).
5. **Cookie `Secure`:** `httpx` не отправляет Secure-cookie по http, браузер на localhost
   отправляет. Тесты теперь подставляют cookie вручную.

## 6. Состояние

- `docker compose ps`: 11 контейнеров, все healthy (access, documents, gateway, ingest,
  models, models-mock, nats, postgres, redis, retrieval, s3).
- Surface-проверки по контейнерам: retrieval 12/12, ingest 9/9, gateway 8/8.
- Все ветки смержены в `main`, запушено в GitHub.

## 7. Что осталось до G2

1. **Сквозной сценарий:** загрузить документ → событие → `ingest` парсит и индексирует →
   `retrieval` находит → `documents` отдаёт wiki-страницу. Требует одновременного запуска
   `documents + ingest + retrieval + models` со **совпадающими ключами** act-токенов.
2. **Ключи в compose:** PEM с переводами строк неудобен в env — нужен файл секретов
   или монтирование ключей (сейчас auth-флоу проверяется только локальным запуском).
3. **Единый NATS-стрим:** `access` публикует в `ACCESS_EVENTS`, `documents` ждёт
   `access.policy.changed.v1` в `CONSULTANT`. Для G2 это не блокер, но долг остаётся.
4. **Заголовки `X-Dev-*`** — три штуки (`X-Dev-User`, `X-Dev-Service`, `X-Dev-Gateway`).
   Все закрыты флагом `AUTH_DEV_MODE`, но перед продом их нужно свести в один механизм.

## 8. Артефакты

- `services/{retrieval,ingest,gateway}` — код, миграции, тесты, Dockerfile, README.
- `deploy/docker-compose.yml` — блоки трёх сервисов (порты 1:1: 8084, 8085, 8080).
- `tests/acceptance/test_{retrieval,ingest,gateway}.py` — 21 приёмочный тест.
- `prompts/codex/{retrieval,ingest,gateway}.md` + три fix-промта.
- `scripts/verify_service.ps1` — харнесс (останавливает конфликтующий контейнер,
  уводит временные каталоги внутрь workspace).
