# Hardening: бэкапы, алерты, приёмочные тесты

Проверено 2026-12-10 на локальном стенде (18 контейнеров + 3 мониторинга).

## 1. Бэкапы

```powershell
.\scripts\backup.ps1                # в backups/<timestamp>/, хранит 7 последних
.\scripts\backup.ps1 -Keep 14       # другая глубина
```

Что делает:

1. `pg_dump -Fc` по каждой базе: `access, docs, chat, index, ingest, audit, dataset,
   training, evaluation, registry`;
2. проверяет каждый дамп через `pg_restore --list` **до** копирования;
3. архивирует S3 (`/data` сервиса `s3`) в `s3data.tgz` и проверяет gzip;
4. пишет `manifest.json` с размерами и SHA256;
5. удаляет бэкапы старше `-Keep`.

**Проверка восстановления (выполнена):** дамп `docs.dump` развёрнут в отдельную базу
`docs_restore_check` — 11 таблиц, 68 документов, затем база удалена. Скрипт завершается
с кодом 1, если хотя бы один дамп не прошёл проверку.

Восстановление одной базы:

```powershell
docker cp backups/<stamp>/docs.dump consultant-postgres-1:/tmp/docs.dump
docker exec consultant-postgres-1 psql -U consultant -d postgres -c "CREATE DATABASE docs_restored"
docker exec consultant-postgres-1 pg_restore -U consultant -d docs_restored --no-owner /tmp/docs.dump
```

S3:

```powershell
docker cp backups/<stamp>/s3data.tgz consultant-s3-1:/tmp/s3data.tgz
docker exec consultant-s3-1 sh -c "cd /data && tar xzf /tmp/s3data.tgz && rm -f /tmp/s3data.tgz"
```

Внимание: `docker compose down -v` удаляет тома (`s3data`, `pgdata`) — не использовать
на стенде с данными.

Рекомендуемый запуск: ежедневно, например Task Scheduler → `powershell -File scripts\backup.ps1`.

## 2. Алерты

Стек мониторинга вынесен в profile `monitoring`:

```powershell
docker compose -f deploy/docker-compose.yml --profile monitoring up -d
```

| Компонент | Адрес | Назначение |
|---|---|---|
| Prometheus | http://localhost:9090 | сбор `/metrics` со всех 12 сервисов |
| Alertmanager | http://localhost:9093 | маршрутизация и дедупликация |
| alerts-sink | http://localhost:8099/alerts | приём вебхуков, журнал в volume `alertsdata` |

Правила (`deploy/monitoring/alerts.yml`, 7 штук):

- `ServiceDown` — цель недоступна > 1 мин (critical);
- `Http5xxRate` — доля 5xx > 5%;
- `RateLimitSpike` — много 429 (клиенты упираются в квоту);
- `GatewayLatencyHigh` — p95 gateway > 2.5 с;
- `ModelsLatencyHigh` — p95 инференса > 10 с;
- `RetrievalDegraded` — поиск уходит в fallback без реранка;
- `ChatErrors` — доля 5xx в чате > 5%.

**Проверка (выполнена):**

- Prometheus: **12/12 targets up**, `promtool check rules` — 7 rules, SUCCESS;
- ручной алерт `PipelineTest` доставлен в `alerts-sink`;
- реальное правило: остановка `dataset` → `ServiceDown firing dataset:8088` → уведомление,
  после старта — `resolved`. Все три события в журнале приёмника.

Просмотр журнала:

```powershell
curl http://localhost:8099/alerts
```

## 3. Приёмочные тесты фазы C

```powershell
python scripts/acceptance_c.py
```

Покрывает реальные HTTP-сценарии через gateway:

| Блок | Проверки |
|---|---|
| auth | `/v1/datasets` без сессии → 401; `/v1/me` → 200 |
| dataset | создание датасета, 2 примера, workflow `draft → pending → approved`, фильтр approved |
| training | создание задания (201), снапшот примеров через внутренний claim (2 примера), отмена |
| evaluation | создание прогона, завершение `succeeded`, непустые метрики, результаты |
| registry | регистрация адаптера, деплой, активная версия адаптера, откат на базовую |

Итог: **18/18 checks passed**. Скрипт сам чистит за собой (отмена прогона, retire адаптера,
удаление датасета; 409 при удалении — датасет ещё связан с прогоном, это ожидаемо).

Тест нашёл реальный дефект сценария: апрув примеров требует двух шагов (`pending` →
`approved`), одним PATCH вернуть 409 `INVALID_TRANSITION`.

## 4. Контрактная поверхность

```powershell
python scripts/check_contract_surface.py --all
# или: make surface-all
```

`--all` сверяет `/openapi.json` каждого запущенного сервиса с закоммиченным контрактом:
пути, методы и `operationId`. Сервисы фазы C добавлены в проверку:

| Сервис | Операций | Результат |
|---|---:|---|
| dataset | 14 | OK |
| training | 11 | OK |
| evaluation | 9 | OK |
| registry | 11 | OK |

Итого по стенду — **11 сервисов, 0 расхождений** (кроме допустимых `/metrics`).
`pilot` исключён из `--all`: он не входит в текущий compose-стенд и проверяется только
явным указанием (`--base-url`).
