Ты выполняешь ПИЛОТНУЮ задачу: маленький сервис `pilot` в репозитории `consultant`
(текущий каталог — корень репозитория).

Цель пилота — проверить процесс разработки, а не сделать продукт. Сервис намеренно
упрощён: FastAPI + SQLite, без Docker, Postgres, NATS и act-токенов.

## Прочитай (только это)

1. `AGENTS.md` — правила репозитория.
2. `docs/briefs/10-pilot.md` — ТЗ: API, схема данных, инварианты, критерии приёмки.
3. `contracts/openapi/pilot-service.yaml` — контракт. Менять нельзя.
4. `services/_template/` — стартовая структура.
5. `tests/acceptance/test_pilot.py` — приёмочные тесты. **Читать можно, менять нельзя.**

## Сделай

1. Скопируй `services/_template` в `services/pilot/`, поправь `pyproject.toml`.
2. Реализуй ровно то, что в контракте: `/healthz`, `/readyz`, `POST /v1/echo`,
   `GET /v1/echo`, `GET /v1/echo/{id}`, `DELETE /v1/echo/{id}`.
3. SQLite-файл `pilot.db` (путь из env `PILOT_DB`), схема создаётся при старте.
4. Идемпотентность, ACL по `X-Dev-User`, мягкое удаление, пагинация, RFC 7807 —
   как в брифе. Коды ошибок — строго из enum в контракте.
5. Свои unit-тесты в `services/pilot/tests/` (они дополняют, но не заменяют приёмочные).
6. README: запуск, env, 3 curl-примера.

## Проверь перед отчётом (обязательно)

Окружение уже готово: venv `.venv` с зависимостями, инфраструктура в Docker, S3-мок на :9000.
Работай интерпретатором из venv — `pytest` в системном Python нет.

Из каталога `services/pilot` (Windows PowerShell):

```powershell
$py = "..\..\.venv\Scripts\python.exe"

& $py -m pip install -e . --no-deps --keyring-provider disabled --no-input
& $py -m pytest -q                                  # свои unit-тесты

# сервис в фоне для приёмочных тестов
$proc = Start-Process -FilePath $py -ArgumentList "-m","uvicorn","app.main:app","--port","8095" -PassThru
Start-Sleep -Seconds 5
try {
    $env:BASE_URL = "http://localhost:8095"
    & $py -m pytest ..\..\tests\acceptance -m pilot -v
    & $py ..\..\scripts\check_contract_surface.py pilot --base-url http://localhost:8095
} finally {
    Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
}
```

Все 11 приёмочных тестов должны быть зелёными, surface-проверка — без расхождений.
Если что-то не запускается — опиши точную команду и ошибку, не изобретай обход.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `AGENTS.md`.
- Добавлять зависимости сверх шаблона (FastAPI, uvicorn, pytest, httpx).
- Делать Docker, миграции Alembic, события, act-токены — это вне рамок пилота.
- Расширять API «для удобства»: лишние эндпоинты допустимы только под `/internal/`.

## Отчёт (главное)

По форме `AGENTS.md` §10, плюс отдельный блок:

```
Время: <сколько заняло>
Неоднозначности в брифе: <список или "нет">
Чего не хватило: <список или "нет">
Что сделал бы иначе в процессе: <2–3 пункта>
```

Этот блок важнее кода: по нему решается, готов ли процесс к волне 1.
