Ты исправляешь замечания приёмки пилотного сервиса `pilot` (репозиторий — текущий каталог).

## Что проверено

Функционально сервис принят: 11/11 приёмочных тестов и surface-проверка контракта зелёные.
Осталось привести код в соответствие с DoD (`AGENTS.md` §8): линтер.

## Задача

`ruff check services/pilot/app services/pilot/tests` находит 8 нарушений. Исправь их,
**не меняя поведение API**:

```
services/pilot/app/main.py:65:25   UP017  Use `datetime.UTC` alias
services/pilot/app/main.py:93:30   S608   Possible SQL injection vector via string query
services/pilot/app/main.py:175:111 E501   Line too long (122 > 110)
services/pilot/app/main.py:200:17  S608   Possible SQL injection vector via string query
services/pilot/app/main.py:200:111 E501   Line too long (120 > 110)
services/pilot/app/main.py:220:32  S608   Possible SQL injection vector via string query
services/pilot/tests/test_pilot_unit.py:54:111  E501 Line too long (119 > 110)
services/pilot/tests/test_pilot_unit.py:143:111 E501 Line too long (116 > 110)
```

Про S608: SQL собирается из константного фрагмента `space_id IN (?,?,?)`, значения идут
плейсхолдерами — инъекции нет. Не переписывай логику ACL: либо `# noqa: S608` с коротким
комментарием-обоснованием, либо вынеси построение предиката в отдельную функцию с noqa.

## Требования

- Не менять контракт, приёмочные тесты (`tests/acceptance/`), бриф и документацию.
- Поведение API, коды ошибок и формат ответов — без изменений.
- После правок: `ruff check services/pilot/app services/pilot/tests` должен быть чистым.

## Проверь

```powershell
$py = "..\..\.venv\Scripts\python.exe"   # из services/pilot
& $py -m ruff check app tests
& $py -m pytest -q
```

`pip install` не нужен и в этой песочнице не работает — запускай из каталога сервиса,
`app` импортируется из текущего каталога.

## Отчёт

Коротко: что изменил, результат `ruff`, результат `pytest -q`. Если что-то не запускается —
точная команда и ошибка.
