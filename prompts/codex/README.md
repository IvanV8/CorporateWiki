# Промты для Codex

Один промт = один сервис = одна ветка. Codex запускается **в отдельном worktree**,
чтобы три параллельных агента не мешали друг другу.

## Подготовка

```bash
# из корня репозитория
git worktree add ../wt-access    -b feat/access
git worktree add ../wt-documents -b feat/documents
git worktree add ../wt-models    -b feat/models

# зависимости (в каждом worktree своё окружение)
cd ../wt-access && python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
```

Перед стартом:

```bash
docker compose -f deploy/docker-compose.yml up -d
python tools/validate_contracts.py
```

## Запуск

Codex запускается из каталога worktree и получает текст промта из соответствующего файла:

| Файл | Сервис | Ветка |
|---|---|---|
| [`pilot.md`](pilot.md) | pilot (**сначала канарейка**) | без ветки, в корне |
| [`access.md`](access.md) | access | `feat/access` |
| [`documents.md`](documents.md) | documents | `feat/documents` |
| [`models.md`](models.md) | models | `feat/models` |

**Начинай с `pilot.md`.** Это 30–60-минутная задача, которая проверяет весь процесс:
Codex реализует сервис по контракту, DeepSeek прогоняет независимые тесты. Если пилот
не прошёл — запускать волну 1 бессмысленно.

```bash
# Windows PowerShell 5.1 (pwsh не установлен)
codex exec --skip-git-repo-check -s workspace-write (Get-Content prompts/codex/pilot.md -Raw)

# bash
codex exec --skip-git-repo-check -s workspace-write "$(cat prompts/codex/pilot.md)"
```

После — проверка: `powershell -File scripts/verify_pilot.ps1`.

## Важно про окружение

- Codex требует записи в `~/.codex/tmp`. В песочнице DSH (`workspace-write`) он падает
  с `Access is denied` — запускай его из обычного терминала, не из-под агента.
- Репозиторий пока не инициализирован (`git init` не делали), поэтому нужен
  `--skip-git-repo-check`. После `git init` флаг можно убрать.
- `pwsh` (PowerShell 7) не установлен, есть только 5.1: `.ps1` с кириллицей сохраняй
  в UTF-8 **с BOM**, иначе парсер видит битую строку.

Пример (флаг автономности зависит от версии Codex — сверься с `codex --help`):

```bash
cd ../wt-access
codex exec --full-auto "$(cat docs/briefs/../../prompts/codex/access.md)"
```

Проще — открыть Codex в каталоге worktree и вставить текст промта первым сообщением.

## Правила для Codex

- Не менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `ARCHITECTURE.md`.
- Не трогать чужие сервисы.
- Свои тесты — только в `services/<name>/tests/`.
- Работать по плану: 10–15 строк в начале, затем код.
- В конце — отчёт строго по `AGENTS.md` §10.

## Что делать, если что-то не так

| Ситуация | Действие |
|---|---|
| Контракт противоречит брифу | остановиться, `CONTRACT CHANGE REQUEST` лиду |
| Не хватает эндпоинта у соседа | использовать фейк-клиент, не ходить в чужую БД |
| Нет Docker/зависимостей | сообщить `blocked` с точной ошибкой, не изобретать обход |
| Тест DeepSeek падает | исправить код, **не** тест |

## После работы

```bash
git add -A && git commit -m "access: initial implementation"
```

PR создаёт Codex или лид; в описание — отчёт. Дальше включается DeepSeek
([`docs/WORKFLOW.md`](../../docs/WORKFLOW.md)).
