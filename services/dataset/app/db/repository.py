import base64
import binascii
import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, Text, cast, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Dataset, Example, IdempotencyKey
from app.domain.errors import DatasetError


def visible(spaces: tuple[str, ...]):
    return Dataset.space_id.in_(spaces) if spaces else Dataset.space_id.is_(None)


def resource_id(value: str, kind: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise DatasetError(404, f"{kind}_NOT_FOUND") from exc


async def get_dataset(
    db: AsyncSession, spaces: tuple[str, ...], dataset_id: UUID, *, lock: bool = False
) -> Dataset:
    query = select(Dataset).where(Dataset.id == dataset_id, visible(spaces))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    dataset = await db.scalar(query)
    if dataset is None:
        raise DatasetError(404, "DATASET_NOT_FOUND")
    return dataset


def example_query(spaces: tuple[str, ...]) -> Select[tuple[Example]]:
    return select(Example).join(Dataset, Example.dataset_id == Dataset.id).where(visible(spaces))


async def get_example(db: AsyncSession, spaces: tuple[str, ...], example_id: UUID) -> Example:
    example = await db.scalar(example_query(spaces).where(Example.id == example_id))
    if example is None:
        raise DatasetError(404, "EXAMPLE_NOT_FOUND")
    return example


async def lock_example_dataset(
    db: AsyncSession, spaces: tuple[str, ...], example_id: UUID
) -> Dataset:
    # All writers lock the parent before touching its examples or recomputing the totals.
    query = (
        select(Dataset)
        .join(Example, Example.dataset_id == Dataset.id)
        .where(Example.id == example_id, visible(spaces))
        .with_for_update(of=Dataset)
    )
    dataset = await db.scalar(query)
    if dataset is None:
        raise DatasetError(404, "EXAMPLE_NOT_FOUND")
    return dataset


async def existing_pairs(
    db: AsyncSession, dataset_id: UUID, pairs: list[tuple[str, str]]
) -> set[tuple[str, str]]:
    if not pairs:
        return set()
    questions, answers = zip(*pairs, strict=True)
    incoming = (
        func.unnest(cast(list(questions), ARRAY(Text)), cast(list(answers), ARRAY(Text)))
        .table_valued("question", "reference_answer")
        .render_derived("incoming")
    )
    query = (
        select(Example.question, Example.reference_answer)
        .join(
            incoming,
            (Example.question == incoming.c.question)
            & (Example.reference_answer == incoming.c.reference_answer),
        )
        .where(Example.dataset_id == dataset_id)
    )
    return {(question, answer) for question, answer in await db.execute(query)}


def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def page[Row: (Dataset, Example)](
    db: AsyncSession,
    query: Select[tuple[Row]],
    model: type[Row],
    limit: int,
    cursor: str | None,
    filters: list,
) -> dict:
    fingerprint = digest(filters)
    if cursor is not None:
        try:
            if len(cursor) > 512:
                raise ValueError()
            payload = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
            saved_fingerprint, raw_time, raw_id = json.loads(payload)
            timestamp = datetime.fromisoformat(raw_time)
            row_id = UUID(raw_id)
            if saved_fingerprint != fingerprint or timestamp.tzinfo is None:
                raise ValueError()
        except (ValueError, TypeError, AttributeError, binascii.Error) as exc:
            raise DatasetError(422, "INVALID_CURSOR", "Invalid cursor for this query") from exc
        query = query.where(tuple_(model.created_at, model.id) < (timestamp, row_id))
    rows = list(await db.scalars(query.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)))
    result: dict = {"items": rows[:limit]}
    if len(rows) > limit:
        last = rows[limit - 1]
        payload = json.dumps([fingerprint, last.created_at.isoformat(), str(last.id)]).encode()
        result["next_cursor"] = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    return result


async def idempotent(
    db: AsyncSession,
    scope: tuple,
    key: UUID | None,
    request: dict,
    action: Callable[[], Awaitable[dict]],
) -> dict:
    if key is None:
        return await action()
    namespace = digest(scope)
    fingerprint = digest(request)
    inserted = await db.scalar(
        insert(IdempotencyKey)
        .values(scope=namespace, key=key, request_hash=fingerprint, response={})
        .on_conflict_do_nothing()
        .returning(IdempotencyKey.key)
    )
    if inserted is None:
        existing = await db.get(IdempotencyKey, (namespace, key))
        if existing.request_hash != fingerprint:
            raise DatasetError(
                409, "IDEMPOTENCY_CONFLICT", "The key was already used with a different request"
            )
        return existing.response

    response = await action()
    await db.execute(
        update(IdempotencyKey)
        .where(IdempotencyKey.scope == namespace, IdempotencyKey.key == key)
        .values(response=response)
    )
    return response
