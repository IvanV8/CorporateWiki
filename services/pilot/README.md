# Pilot

Локальный FastAPI + SQLite сервис. Команды из `services/pilot` (PowerShell):

```powershell
$py = '..\..\.venv\Scripts\python.exe'
& $py -m pip install -e . --no-deps --keyring-provider disabled --no-input
& $py -m uvicorn app.main:app --port 8095
```

Env: `PILOT_DB` — путь SQLite (dev default `pilot.db`, родительский каталог должен
существовать); `AUTH_DEV_MODE` — только `true` включает dev-доступ (dev default `true`).
При отключении защищённые маршруты возвращают 401 `VALIDATION_ERROR`.
Схема создаётся при старте. `X-Dev-User`: `<id>:<roles>:<spaces>`, списки через запятую.
Роли не дают обхода ACL. Ключ идемпотентности UUID, область `(actor, key)`,
хеш SHA256 исходных байтов тела (изменение форматирования JSON меняет хеш).
Повтор POST после удаления возвращает первоначальную запись (201); GET/DELETE — 410.
Ключи сохраняются без TTL. Сортировка `(created_at DESC, id DESC)`;
cursor кодирует последнюю пару и не зависит от наличия граничной записи.

Три curl-примера; `<id>` заменить значением из POST:

```powershell
curl.exe -X POST http://localhost:8095/v1/echo -H 'X-Dev-User: alice:admin:hr' -H 'Idempotency-Key: 7b21aaf8-b6fa-4774-9d04-64c48a5593da' -H 'Content-Type: application/json' --data-raw '{"message":"hello","space_id":"hr"}'
curl.exe 'http://localhost:8095/v1/echo?limit=2' -H 'X-Dev-User: alice:admin:hr'
curl.exe -X DELETE 'http://localhost:8095/v1/echo/<id>' -H 'X-Dev-User: alice:admin:hr'
```

Проверки; приёмка и surface требуют запущенного сервиса:

```powershell
& $py -m pytest -q
$env:BASE_URL = 'http://localhost:8095'
& $py -m pytest ..\..\tests\acceptance -m pilot -v
& $py ..\..\scripts\check_contract_surface.py pilot --base-url http://localhost:8095
```

`/healthz` проверяет процесс, `/readyz` открывает существующую БД в read-only режиме
и проверяет обе таблицы; ошибка SQLite возвращает 503 `STORAGE_UNAVAILABLE`.
Docker, события, act-токены и Prometheus исключены из пилота.
