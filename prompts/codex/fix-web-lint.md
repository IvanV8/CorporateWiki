Исправление веб-приложения `web` (worktree `feat/web`, текущий каталог — его корень).

## Что уже работает

`npm install` выполнен, `npm run build` проходит: 9 маршрутов, TypeScript strict.

## Что нужно исправить

`npm run lint` падает из-за предупреждений (в конфиге `--max-warnings=0`):

```
eslint.config.mjs  5:1   import/no-anonymous-default-export
postcss.config.mjs 1:1   import/no-anonymous-default-export
src/components/admin-documents.tsx 43:85  react-hooks/exhaustive-deps ('docs')
src/components/admin-documents.tsx 53:125 react-hooks/exhaustive-deps ('chunks', 'doc', 'versions')
```

Требуется:

1. В конфигах вынести объект/массив в именованную переменную и экспортировать её.
2. В `admin-documents.tsx` исправить зависимости `useCallback` **без изменения поведения**
   (включить зависимости или перестроить так, чтобы они не требовались).
3. `npm run lint` должен завершиться без ошибок и предупреждений.
4. `npm run build` должен продолжать проходить.

## Нельзя

- Менять `contracts/**`, `tests/acceptance/**`, `docs/**`, `deploy/**`.
- Менять `services/**`.
- Отключать правила ESLint или понижать `--max-warnings`.

## Отчёт

Что изменил, вывод `npm run lint` и `npm run build`.
