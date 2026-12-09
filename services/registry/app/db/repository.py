import base64
import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Deployment, IdempotencyRecord, ModelVersion
from app.domain.errors import Problem


async def _lock(db: AsyncSession, *scope: str) -> None:
    lock_bytes = hashlib.sha256(json.dumps(scope).encode()).digest()[:8]
    lock_key = int.from_bytes(lock_bytes, signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})


async def lock_alias(db: AsyncSession, alias: str) -> None:
    await _lock(db, "alias", alias)


async def idempotency_replay(
    db: AsyncSession, operation: str, actor: str, key: UUID, request_hash: str
) -> dict | None:
    await _lock(db, "idempotency", operation, actor, str(key))
    record = await db.get(IdempotencyRecord, (operation, actor, str(key)))
    if record is None:
        return None
    if record.request_hash != request_hash:
        raise Problem(422, "IDEMPOTENCY_KEY_REUSED")
    return record.response


async def find_model(db: AsyncSession, model_version_id: str) -> ModelVersion | None:
    if "\x00" in model_version_id:
        return None
    return await db.get(ModelVersion, model_version_id)


async def find_model_for_update(db: AsyncSession, model_version_id: str) -> ModelVersion:
    # Read the immutable alias first. Acquire its lock before reading any mutable state.
    alias = None
    if "\x00" not in model_version_id:
        alias = await db.scalar(select(ModelVersion.alias).where(ModelVersion.id == model_version_id))
    if alias is None:
        raise Problem(404, "MODEL_NOT_FOUND")
    await lock_alias(db, alias)
    return await db.get_one(ModelVersion, model_version_id, populate_existing=True)


async def has_version(db: AsyncSession, alias: str, version: int) -> bool:
    query = select(ModelVersion.id).where(ModelVersion.alias == alias, ModelVersion.version == version)
    return await db.scalar(query) is not None


async def create_model(db: AsyncSession, **values) -> ModelVersion:
    statement = (
        insert(ModelVersion)
        .values(**values)
        .on_conflict_do_nothing(constraint="uq_model_versions_alias_version")
        .returning(ModelVersion)
    )
    model = await db.scalar(statement)
    if model is None:
        raise Problem(409, "VERSION_EXISTS")
    return model


async def active_for_alias(db: AsyncSession, alias: str) -> ModelVersion | None:
    if "\x00" in alias:
        return None
    query = select(ModelVersion).where(ModelVersion.alias == alias, ModelVersion.status == "deployed")
    return await db.scalar(query)


async def latest_deployment(db: AsyncSession, alias: str) -> Deployment | None:
    query = (
        select(Deployment)
        .where(Deployment.alias == alias)
        .order_by(Deployment.created_at.desc(), Deployment.id.desc())
        .limit(1)
    )
    return await db.scalar(query)


async def list_active(db: AsyncSession) -> list[tuple[ModelVersion, Deployment]]:
    query = (
        select(ModelVersion, Deployment)
        .join(
            Deployment,
            (Deployment.model_version_id == ModelVersion.id)
            & (Deployment.created_at == ModelVersion.deployed_at),
        )
        .where(ModelVersion.status == "deployed")
        .order_by(ModelVersion.alias)
    )
    return [tuple(row) for row in await db.execute(query)]


def _encode_cursor(created_at: datetime, row_id: str) -> str:
    payload = json.dumps([created_at.isoformat(), row_id]).encode()
    return base64.urlsafe_b64encode(payload).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        payload = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(payload, list) or len(payload) != 2 or not all(isinstance(s, str) for s in payload):
            raise ValueError()
        timestamp, row_id = payload
        at = datetime.fromisoformat(timestamp)
        if at.tzinfo is None or str(UUID(row_id)) != row_id:
            raise ValueError()
        return at.astimezone(UTC), row_id
    except (ValueError, OverflowError, RecursionError) as exc:
        raise Problem(422, "INVALID_CURSOR") from exc


async def _page[Row: (ModelVersion, Deployment)](
    db: AsyncSession,
    query: Select[tuple[Row]],
    model: type[Row],
    limit: int,
    cursor: str | None,
) -> tuple[list[Row], str | None]:
    if cursor is not None:
        query = query.where(tuple_(model.created_at, model.id) < _decode_cursor(cursor))
    rows = list(await db.scalars(query.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)))
    if len(rows) <= limit:
        return rows, None
    last = rows[limit - 1]
    return rows[:limit], _encode_cursor(last.created_at, last.id)


async def list_models(
    db: AsyncSession, kind: str | None, status: str | None, limit: int, cursor: str | None
) -> tuple[list[ModelVersion], str | None]:
    query = select(ModelVersion)
    if kind is not None:
        query = query.where(ModelVersion.kind == kind)
    if status is not None:
        query = query.where(ModelVersion.status == status)
    return await _page(db, query, ModelVersion, limit, cursor)


async def list_deployments(
    db: AsyncSession, alias: str | None, limit: int, cursor: str | None
) -> tuple[list[Deployment], str | None]:
    query = select(Deployment)
    if alias is not None:
        query = query.where(Deployment.alias == alias) if "\x00" not in alias else query.where(False)
    return await _page(db, query, Deployment, limit, cursor)
