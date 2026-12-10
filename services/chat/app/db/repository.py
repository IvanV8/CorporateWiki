import base64
import hashlib
import json
from datetime import datetime

from sqlalchemy import func, select, text, tuple_
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import Citation, Idempotency, Message, Session
from app.domain.errors import Problem


def session_scope(user) -> list[ColumnElement[bool]]:
    return [Session.user_id == user.id, Session.space_ids.contained_by(list(user.spaces))]


def message_scope(user) -> list[ColumnElement[bool]]:
    return [Message.space_ids.contained_by(list(user.spaces))]


async def get_session(db, user, session_id, lock=False):
    conditions = [Session.id == session_id, *session_scope(user)]
    query = select(Session).where(*conditions)
    if lock:
        query = query.with_for_update()
    item = await db.scalar(query)
    if item is None:
        raise Problem(404, "SESSION_NOT_FOUND")
    return item


async def session_view(db, item, user):
    conditions = [Message.session_id == item.id, *session_scope(user), *message_scope(user)]
    count = await db.scalar(select(func.count()).select_from(Message).join(Session).where(*conditions))
    return dict(
        id=item.id,
        user_id=item.user_id,
        title=item.title,
        space_ids=item.space_ids,
        created_at=item.created_at.isoformat(),
        updated_at=item.updated_at.isoformat(),
        message_count=count,
    )


async def message_view(db, item, user):
    citations = list(
        await db.scalars(
            select(Citation.payload)
            .where(
                Citation.message_id == item.id,
                Citation.space_id.in_(user.spaces),
                Citation.deleted.is_(False),
            )
            .order_by(Citation.idx)
        )
    )
    result = dict(
        id=item.id,
        session_id=item.session_id,
        role=item.role,
        content=item.content,
        created_at=item.created_at.isoformat(),
        citations=citations,
        degraded=item.degraded,
        usage=dict(
            prompt_tokens=item.prompt_tokens,
            completion_tokens=item.completion_tokens,
            latency_ms=item.latency_ms,
        ),
    )
    if item.finish_reason:
        result["finish_reason"] = item.finish_reason
    return result


def encode_cursor(timestamp, item_id):
    return base64.urlsafe_b64encode(json.dumps([timestamp.isoformat(), item_id]).encode()).decode()


def decode_cursor(value):
    try:
        timestamp, item_id = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
        timestamp = datetime.fromisoformat(timestamp)
        if timestamp.tzinfo is None or not isinstance(item_id, str):
            raise ValueError()
        return timestamp, item_id
    except (ValueError, TypeError, UnicodeError) as exc:
        raise Problem(422, "INVALID_CURSOR") from exc


def paginate(query, timestamp, item_id, cursor, limit, descending=False):
    if cursor:
        pair = tuple_(timestamp, item_id)
        query = query.where(pair < decode_cursor(cursor) if descending else pair > decode_cursor(cursor))
    order = (timestamp.desc(), item_id.desc()) if descending else (timestamp, item_id)
    return query.order_by(*order).limit(limit + 1)


async def idempotency(db, scope, key, body):
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    # Transaction-scoped PostgreSQL lock also serializes first use of a previously absent key.
    lock_id = int.from_bytes(hashlib.sha256(f"{scope}:{key}".encode()).digest()[:8], "big", signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_id})
    previous = await db.get(Idempotency, (scope, key))
    if previous and previous.request_hash != digest:
        raise Problem(409, "IDEMPOTENCY_CONFLICT")
    return previous, digest
