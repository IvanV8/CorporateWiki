# Корпоративный консультант: чат + RAG + wiki

Локальная LLM отвечает на вопросы по корпоративной библиотеке документов, каждое
утверждение подкреплено ссылкой на конкретный фрагмент wiki. Документы публикуются
как wiki-страницы, админ загружает и обновляет их, поиск индексируется асинхронно.

## Документы

| Файл | Что внутри |
|---|---|
| [`prompt_corporate_rag_wiki.md`](prompt_corporate_rag_wiki.md) | Исходное ТЗ-промт |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | Архитектура: сервисы, потоки, ADR, деградация |
| [`contracts/README.md`](contracts/README.md) | Контракты: 8 OpenAPI, AsyncAPI, схемы событий |
| [`AGENTS.md`](AGENTS.md) | Правила для агентов-разработчиков |
| [`docs/PLAN.md`](docs/PLAN.md) | Волны, владение, шлюзы интеграции, промт запуска агента |
| [`docs/WORKFLOW.md`](docs/WORKFLOW.md) | Codex пишет, DeepSeek проверяет: роли, границы, цикл приёмки |
| [`docs/TESTPLAN.md`](docs/TESTPLAN.md) | Матрица «критерий брифа → тест», adversarial-набор, аудит |
| [`prompts/codex/`](prompts/codex/README.md) | Готовые промты для Codex по сервисам волны 1 |
| [`tests/acceptance/`](tests/acceptance/) | Независимые приёмочные тесты (black-box) |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | Стек, режимы запуска, локальный стенд, масштабирование, Kubernetes |
| [`docs/briefs/`](docs/briefs/) | Самодостаточные ТЗ на каждый сервис |

## Структура

```
contracts/          контракты (источник истины, менять только через лида)
services/           сервисы: gateway, access, documents, ingest, retrieval, chat, models, audit
  _template/        стартовый скелет
apps/web/           Next.js (появится в волне 3)
deploy/             docker-compose, initdb
tools/              валидатор контрактов, моки моделей
docs/               план и брифы
```

## Быстрый старт

```bash
cp .env.example .env

# 1. Окружение (Windows: нужен флаг keyring, иначе pip зависает)
python -m venv .venv
.venv\Scripts\python -m pip install --keyring-provider disabled --no-input --no-cache-dir -r tools/requirements-dev.txt

# 2. Инфраструктура + фейковые модели (без GPU)
docker compose -f deploy/docker-compose.yml up -d

# 3. Проверить окружение и контракты
.venv\Scripts\python scripts/preflight.py
.venv\Scripts\python tools/validate_contracts.py

# 4. Взять шаблон и запустить свой сервис
cp -r services/_template services/documents
cd services/documents && .venv\Scripts\python -m uvicorn app.main:app --port 8082
```

Фейковый LLM поднимается на `http://localhost:8090` — этого достаточно для разработки
`retrieval`, `ingest` и `chat`.

## Как идёт разработка

Работают несколько агентов, каждый со своим сервисом и своим брифом. Волны:

1. `access`, `documents`, `models`
2. `retrieval`, `ingest`, `gateway`
3. `chat`, `audit`, `web`
4. интеграция, нагрузка, e2e

Правила, критерии приёмки и шлюзы — в [`docs/PLAN.md`](docs/PLAN.md) и [`AGENTS.md`](AGENTS.md).

## Статус

- [x] ТЗ, архитектура, контракты, схемы событий
- [x] Пакет запуска: правила, брифы, скелет, compose, мок моделей, CI
- [x] Окружение: venv, Docker, postgres+pgvector, redis, nats, S3-мок
- [x] Пилот Codex ↔ DeepSeek: 11/11 приёмочных ([результат](docs/PILOT-RESULT.md))
- [x] Волна 1: access, documents, models — 35/35 приёмочных, G1 ([результат](docs/WAVE1-RESULT.md))
- [x] Волна 2: retrieval, ingest, gateway — 20/20 приёмочных ([результат](docs/WAVE2-RESULT.md))
- [x] Шлюз G2: сквозной upload → index → wiki ([результат](docs/G2-RESULT.md))
- [x] Волна 3: chat, audit, web + G3 ([результат](docs/WAVE3-RESULT.md))
