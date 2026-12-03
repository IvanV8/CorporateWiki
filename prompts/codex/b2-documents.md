Ты реализуешь изменения B2 в сервисе `documents`. Worktree — текущий каталог.

## Что уже сделано (лидом)

Контракт обновлён, менять его нельзя: `contracts/openapi/documents-service.yaml`.

Добавлены:
- `Document.owner` (`{id, display_name}`, nullable), `Document.department`, `Document.folder_id`;
- `CreateDocumentRequest.department`, `.folder_id`; `UpdateDocumentRequest.department`, `.folder_id` (nullable — перенос);
- параметры списка `folder_id`, `department` (поиск `q`, `status`, `tag`, `sort` уже есть);
- эндпоинты `/v1/folders` (GET, POST) и `/v1/folders/{folderId}` (PATCH, DELETE);
- схемы `Folder`, `FolderList`, `CreateFolderRequest`, `UpdateFolderRequest`.

## Задача

1. **БД и миграция:** таблица `folders` (`id, space_id, name, parent_id NULL, created_at, updated_at`,
   уникальность `(space_id, parent_id, name)`), колонки `documents.department`, `documents.folder_id`
   (FK на folders, `ON DELETE SET NULL`). Миграция идемпотентна, откат работает.
2. **Folder API:** список по `space_id` (ACL: только пространства из токена, иначе 403),
   создание/переименование/перенос/удаление только admin; удаление непустой папки → 409
   `FOLDER_NOT_EMPTY`; дубль имени → 409 `FOLDER_EXISTS`; `document_count` — число документов.
3. **Документы:** принимать и отдавать `department`, `folder_id`; при создании
   `owner = {id: sub из токена, display_name: claim name, если есть, иначе id}`;
   список фильтровать по `folder_id` и `department`; `current_version` в ответах обязателен.
4. **ACL:** папки и документы чужого пространства не видны ни в списке, ни по id (404/403 по контракту).
5. **События:** `documents.folder.created.v1` / `.deleted.v1` через outbox (схемы не обязательны —
   используй существующий формат `documents.*`), либо не публикуй вовсе — реши и опиши.
6. **Тесты:** API на все новые эндпоинты (успех, 401, 403, 404, 409), ACL по пространствам,
   миграция на пустой БД. Положи в `services/documents/tests/`.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`, другие сервисы.
- Менять существующие поля и поведение старых эндпоинтов.

## Проверка

Тесты запускать не требуется (прогонит лид), но:

```powershell
cd services/documents
..\..\.venv\Scripts\python.exe -m ruff check --no-cache app tests
```

должен быть чистым. Убедись, что все `operationId` из контракта реализованы.

## Отчёт

По форме `AGENTS.md` §10 + отдельно: как хранится owner, как считается `document_count`,
что происходит при удалении папки с документами.
