Ты реализуешь админку (фаза B) в `apps/web`. Worktree — текущий каталог. Зависимости уже стоят.

## Контекст

Фаза A1 уже сделана: дизайн-токены, Inter, светлая тема, shell с сайдбаром,
страницы вики и чата. Стиль и токены — в `apps/web/src/app/globals.css`,
`apps/web/tailwind.config.ts`, компоненты в `apps/web/src/components/`.
Дизайн — `F:\Corporate wiki\Corporate Wiki AI.pen`, инвентарь — `docs/DESIGN-INVENTORY.md`
(раздел «02 — Knowledge Management», «04 — Audit & Administration»).

Доступные через gateway API (проверены, отвечают 200):
- `GET /v1/documents?space_id=&status=&limit=&cursor=`
- `GET /v1/documents/{id}`, `/content`, `/versions`, `/versions/{no}`, `/status`
- `POST /v1/documents` (создание), `DELETE /v1/documents/{id}`, `PATCH`
- `POST /v1/uploads` → presigned URL → PUT файла
- `POST /v1/reindex` (admin): переиндексация
- `POST /v1/search` и `/v1/playground` (editor/admin): `{query, space_ids[], top_k, mode}`
- `GET /v1/events?limit=&cursor=&action=&outcome=&entity_id=` (admin)
- `GET /v1/events/{event_id}`, `GET /v1/events/export` (CSV)
- `GET /v1/spaces`

## Что сделать

1. **`/admin/documents`** — таблица: название, тип, пространство, статус, обновлён;
   фильтры по пространству и статусу, поиск; кнопка загрузки (drag-and-drop,
   `POST /v1/uploads` + PUT); ссылка на карточку; удаление с подтверждением.
2. **`/admin/documents/[id]`** — метаданные, стадии обработки (`/status`),
   список версий (`/versions`), превью markdown (`/content`), кнопки
   «Переиндексировать» (`POST /v1/reindex`) и «Удалить».
3. **`/admin/rag`** — инспектор: запрос + выбор пространства → `POST /v1/search`;
   список фрагментов с `score_rerank`/`score_fused`, превью чанка, документ/версия/раздел,
   переход в документ по `#chunk-…`; переключатель `mode: hybrid|vector|lexical`.
4. **`/admin/audit`** — журнал: время, актор, действие, объект, результат;
   фильтры (действие, результат, дата), деталь события (`/v1/events/{id}`),
   экспорт CSV (`/v1/events/export`).
5. **`/admin/users`** — список пространств и участников (что доступно из API);
   если данных не хватает — честное пустое состояние «требует расширения API»,
   без фейковых данных.
6. **`/admin/settings`**, **`/admin/datasets`**, **`/admin/training`**,
   **`/admin/evaluation`**, **`/admin/registry`** — оформленные заглушки
   с текстом «следующая фаза» и навигацией назад (эти API появятся в фазе C).
7. **Навигация**: админские пункты в сайдбаре ведут на эти страницы и видны
   ролям `admin`/`editor` (из `/v1/me`), остальным — скрыты.
8. **Стиль**: токены и компоненты фазы A1, Lucide, светлая тема, адаптив.
   Таблицы — с горизонтальным скроллом на узких экранах.

## Нельзя

- Менять `services/**`, `contracts/**`, `tests/**`, `docs/**`, `deploy/**`.
- Добавлять новые API-вызовы, которых нет в списке.
- Показывать вымышленные данные в заглушках.
- Ломать существующие `/wiki`, `/chat`, `/login`.

## Проверка (обязательно)

```powershell
cd apps/web
npm run lint     # 0 ошибок и предупреждений
npm run build
```

`npm install` не запускать — зависимости установлены.

## Отчёт

Что сделано по страницам, какие API использованы, результаты lint/build,
что осталось на фазу C.
