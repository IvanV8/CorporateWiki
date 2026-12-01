Ты реализуешь веб-приложение `web` (волна 3) в репозитории `consultant`. Текущий каталог — worktree `feat/web`.

## Прочитай (только это)

1. `AGENTS.md`.
2. `docs/briefs/09-web.md` — твоё ТЗ.
3. `contracts/openapi/gateway-public.yaml` — публичная точка входа и `x-routes`.
4. `contracts/openapi/documents-service.yaml`, `chat-service.yaml`, `audit-service.yaml` —
   только те эндпоинты, которые вызывает UI.
5. `contracts/examples/chat-sse-stream.txt` — формат SSE.
6. `contracts/CONVENTIONS.md` — ошибки, cookie, пагинация.

## Задача

Next.js 15 (App Router) + TypeScript strict + Tailwind: wiki, чат, админка.
Тонкий клиент — вся логика на бэкенде, UI только вызывает gateway.

## Обязательно

- `apps/web` (создай каталог), `npm` (pnpm не установлен).
- Страницы: `/` (redirect), `/login`, `/wiki`, `/wiki/[space]/[slug]`, `/chat`,
  `/chat/[id]`, `/admin/documents`, `/admin/audit`.
- Запросы к gateway: `NEXT_PUBLIC_API_BASE=http://localhost:8080`, `credentials: 'include'`.
- Чат: `POST` + `fetch` + `ReadableStream` (EventSource не умеет POST); парсер SSE
  (`event:`/`data:`, буфер по `\n\n`, `: ping`); рендер цитат кликабельными ссылками
  `/wiki/{space}/{slug}#chunk-...`.
- Wiki: markdown через `react-markdown` + `remark-gfm` + `rehype-sanitize`;
  `dangerouslySetInnerHTML` запрещён; внешние ссылки `rel="noopener noreferrer"`.
- Состояния: скелетоны, пустые состояния, ошибки с retry, `no_answer` — отдельное состояние.
- Доступность: клавиатура, `aria-live` для стрима, тёмная тема.
- `npm run build` и `npm run lint` должны проходить без ошибок TypeScript (`strict`).

## Ограничения окружения

- Node 23, npm 11. `pnpm` нет — используй `npm`.
- Бэкенд (`gateway`) в compose поднят, но полноценный вход требует act-ключей;
  для проверки UI достаточно `npm run build` и `npm run lint`. Запуск dev-сервера
  и Playwright — по желанию, лид проверит отдельно.
- Не устанавливай тяжёлые UI-библиотеки: Tailwind + `shadcn/ui`-подход допустим,
  но без генератора — просто компоненты.

## Границы

- Не менять `deploy/**`, `contracts/**`, `tests/acceptance/**`, `docs/**`,
  `ARCHITECTURE.md`, сервисы в `services/`.
- Не реализовывать бизнес-логику и авторизацию на клиенте (только скрытие кнопок по роли).

## Отчёт

План 10–15 строк, затем код; в конце — отчёт по `AGENTS.md` §10 и явно: как парсится SSE,
как санитизируется markdown, что показано при `no_answer`.
