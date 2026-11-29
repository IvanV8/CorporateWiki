# Контракты

Машиночитаемые контракты интеграции. Источник истины для клиентов и для CI —
**эти файлы**, а не реализация.

| Файл | Что описывает |
|---|---|
| [`CONVENTIONS.md`](CONVENTIONS.md) | Общие правила: ошибки, идемпотентность, пагинация, события, версионирование |
| [`openapi/gateway-public.yaml`](openapi/gateway-public.yaml) | Публичная точка входа: OIDC, сессии, таблица маршрутов `x-routes` |
| [`openapi/access-service.yaml`](openapi/access-service.yaml) | Пользователи, роли, пространства, act-токены |
| [`openapi/documents-service.yaml`](openapi/documents-service.yaml) | Документы, версии, wiki-контент, загрузка |
| [`openapi/ingest-service.yaml`](openapi/ingest-service.yaml) | Задания индексации, reindex, прогресс |
| [`openapi/retrieval-service.yaml`](openapi/retrieval-service.yaml) | Поиск, rerank, namespace/alias индекса |
| [`openapi/chat-service.yaml`](openapi/chat-service.yaml) | Сессии, сообщения, SSE-стрим, цитаты |
| [`openapi/models-service.yaml`](openapi/models-service.yaml) | Шлюз к LLM/эмбеддингам/rerank |
| [`openapi/audit-service.yaml`](openapi/audit-service.yaml) | Журнал действий, экспорт |
| [`asyncapi.yaml`](asyncapi.yaml) | Каналы шины, CloudEvents-конверт, операции |
| [`schemas/*.json`](schemas/) | JSON Schema полезной нагрузки каждого события |
| [`examples/`](examples/) | Примеры запросов/ответов для тестов |

## Архитектурный контекст

Границы сервисов, владение данными и обоснование решений — в
[`../ARCHITECTURE.md`](../ARCHITECTURE.md).

## Проверка локально

```bash
python tools/validate_contracts.py
```

Скрипт проверяет: структуру YAML, дубликаты ключей, разрешимость всех `$ref`,
валидность JSON-схем, уникальность `operationId`, наличие `responses`, связность
каналов AsyncAPI. Внешних зависимостей не требует.

Полный набор проверок в CI (после установки инструментов):

```bash
npx @redocly/cli lint openapi/*.yaml
npx @asyncapi/cli validate asyncapi.yaml
npx oasdiff breaking --base origin/main --revision HEAD
npx @stoplight/spectral-cli lint openapi/*.yaml
```

## Генерация клиентов

| Язык | Инструмент | Команда |
|---|---|---|
| TypeScript | `openapi-typescript` | `npx openapi-typescript openapi/chat-service.yaml -o apps/web/src/api/chat.d.ts` |
| Python | `datamodel-code-generator` | `datamodel-codegen --input openapi/retrieval-service.yaml --output services/retrieval_client.py` |
| Из событий | `quicktype` / своя генерация по JSON Schema | `quicktype -s schema schemas/*.json` |

Сгенерированный код не редактируется вручную и не коммитится как «ручной» модуль:
он перегенерируется в CI и падает, если отличается от закоммиченного.

## Правила изменения

1. PR с изменением контракта идёт **раньше** PR с реализацией.
2. Ломающее изменение → новый мажор (`/v2`, `.v2`), параллельная поддержка ≥ 1 релиз.
3. Новое событие → файл в `schemas/`, запись в `asyncapi.yaml`, пример, тест на двойную доставку.
4. Изменение ACL-семантики — обязательный ревью архитектора и e2e-тест на отсутствие утечки.
