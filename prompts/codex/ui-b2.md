Ты завершаешь B2 в UI: подключаешь новые поля и разделы админки. Worktree — текущий каталог.

## Что уже есть

Фазы A1 и B сделаны (дизайн-токены, shell, wiki, чат, админка документов/RAG/аудита).
Бэкенд B2 реализован и работает через gateway (проверено лидом):

- `GET /v1/folders?space_id=&parent_id=` → `{items: [Folder]}`;
- `POST /v1/folders` `{space_id, name, parent_id?}` + `Idempotency-Key` → 201 `Folder`;
- `PATCH /v1/folders/{id}` `{name?, parent_id?}`; `DELETE /v1/folders/{id}` → 204 / 409 `FOLDER_NOT_EMPTY`;
- `GET /v1/documents?space_id=&q=&status=&folder_id=&department=&limit=&cursor=`
  — `q` теперь серверный, добавлены `folder_id`, `department`;
- `Document` теперь содержит `owner {id, display_name}`, `department`, `folder_id`;
- `GET /v1/users?q=&role=&space_id=&limit=&cursor=` → `{items, next_cursor}`;
- `GET /v1/users/{id}`; `PATCH /v1/users/{id}` `{roles?, spaces?}` (admin; self-demotion → 409).

Контракты: `contracts/openapi/documents-service.yaml`, `access-service.yaml`,
`gateway-public.yaml`. Схемы — там.

## Что сделать

1. **Документы (`/admin/documents`)**
   - дерево папок слева (по выбранному пространству), выбор папки фильтрует список;
   - создание папки (диалог), переименование, удаление (409 → понятное сообщение);
   - поиск по `q` с debounce 300 мс, серверная пагинация по `cursor`;
   - колонки: название, департамент, владелец (`owner.display_name`), статус, обновлён;
   - пустые состояния и скелетоны.
2. **Карточка документа (`/admin/documents/[id]`)**
   - показать `owner`, `department`, `folder_id` (название папки);
   - «Переместить в папку» → `PATCH /v1/documents/{id}` с `folder_id`
     (если API требует `If-Match`, взять `ETag` из `GET /v1/documents/{id}`);
   - не ломать версии, превью, переиндексацию.
3. **Пользователи (`/admin/users`)**
   - таблица из `GET /v1/users`: имя, почта, роли, пространства;
   - фильтры `q`, `role`, `space_id`, пагинация;
   - редактирование: выбрать роли и пространства → `PATCH /v1/users/{id}`;
   - ошибку 409 `SELF_DEMOTION` показывать человеческим текстом.
4. **Навигация**: под «Документы» добавить «Папки» (или дерево внутри страницы);
   «Пользователи и доступ» ведёт на реальную таблицу.

## Нельзя

- Менять `services/**`, `contracts/**`, `tests/**`, `docs/**`, `deploy/**`.
- Добавлять вызовы API, которых нет в списке.
- Показывать выдуманные данные.
- Ломать `/wiki`, `/chat`, RAG-инспектор, аудит.

## Проверка

```powershell
cd apps/web
npm run lint     # 0 ошибок и предупреждений
npm run build
```

`npm install` не запускать — зависимости установлены.

## Отчёт

Что подключено, какие API использованы, результаты lint/build, ограничения.
