Исправление сервиса `chat` (worktree `feat/chat`, текущий каталог — его корень).

## Проблема (найдена на G3)

`POST /v1/sessions` возвращает **500**:

```
File "services/chat/app/api/routes.py", line 85, in create_session
    result = await session_view(db, item, user)
File "services/chat/app/db/repository.py", line 31, in session_view
    count = await db.scalar(select(func.count()).select_from(Message).where(
        Message.session_id == item.id, *message_scope(user)
    ))
...
NotImplementedError: Operator 'getitem' is not supported on this expression
```

`message_scope(user)` возвращает не список SQL-условий, поэтому `*message_scope(user)`
подставляет в `where()` что-то не то. Проверь все места, где используется
`message_scope` / `session_scope` (в `repository.py`, `routes.py`), и приведи к виду:

```python
conditions = [Message.session_id == item.id, *scope_conditions(user)]
select(func.count()).select_from(Message).where(*conditions)
```

где `scope_conditions(user)` — список булевых SQL-выражений (ACL по `user.spaces`
и владельцу сессии), а не ORM-объект, не dict и не `None`.

Требования:
- список сессий и `message_count` должны работать;
- ACL остаётся в SQL: пользователь видит только свои сессии;
- поведение API и формат ответов не меняются.

## Проверка

Запускать тесты не требуется. Сверься сам: `message_scope` возвращает `list` выражений,
`where(*...)` получает корректные условия, нет `getitem` по выражениям.

## Отчёт

Что было причиной, как исправлено, затронуты ли другие вызовы.
