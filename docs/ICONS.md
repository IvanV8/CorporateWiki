# Иконки

**Источник:** `F:\Corporate wiki\icons` (набор lucide-static v1.87, 52 шт., лицензия ISC).
Недостающие 11 иконок добавлены из того же релиза `lucide-static@1.87.0`.
Итог: **63 SVG** в `apps/web/public/icons/`.

## Как подключено

- Файлы лежат в `public/icons/<kebab-case>.svg` и отдаются как статические ассеты.
- Компонент: `apps/web/src/components/icon.tsx`.
- Рендер — через CSS-маску, поэтому иконка наследует `currentColor`:

```tsx
<Icon name="book-open" size={16} />
```

- Список допустимых имён — `ICON_NAMES` (генерируется из файлов, тип `IconName`).
- `lucide-react` из зависимостей удалён: один источник иконок, без дублей.

## Почему маска, а не inline-SVG

Правила репозитория запрещают `dangerouslySetInnerHTML`. Маска даёт тот же результат:
цвет берётся из текста, размер — из пропа, лишних обёрток нет.

## Добавить иконку

1. Положить SVG в `apps/web/public/icons/<name>.svg`.
2. Выполнить `python scripts/add_icons.py` — обновит `ICON_NAMES` и заменит
   оставшиеся импорты `lucide-react`, если они есть.
3. `npm run lint && npm run build`.

## Важно для Docker

`apps/web/Dockerfile` в runtime-стадии копирует `public/` — без этого иконки
отдавали 404 (standalone-сборка не включает `public` автоматически).
