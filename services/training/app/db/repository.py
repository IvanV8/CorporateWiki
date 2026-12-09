import base64
import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Idempotency, Job, append_log
from app.domain.errors import Problem


async def get_job(db: AsyncSession, owner_id: str, job_id: str, *, lock: bool = False) -> Job:
    query = select(Job).where(Job.id == job_id, Job.created_by == owner_id)
    if lock:
        query = query.with_for_update()
    item = None if "\x00" in job_id else await db.scalar(query)
    if item is None:
        raise Problem(404, "JOB_NOT_FOUND")
    return item


def _encode_cursor(job: Job) -> str:
    payload = json.dumps([job.created_at.isoformat(), job.id]).encode()
    return base64.urlsafe_b64encode(payload).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        payload = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(payload, list) or len(payload) != 2 or not all(isinstance(s, str) for s in payload):
            raise ValueError()
        timestamp, job_id = payload
        dt = datetime.fromisoformat(timestamp)
        if dt.tzinfo is None or str(UUID(job_id)) != job_id:
            raise ValueError()
        return dt.astimezone(UTC), job_id
    except (ValueError, OverflowError) as exc:
        raise Problem(422, "INVALID_CURSOR") from exc


async def list_jobs(
    db: AsyncSession, owner_id: str, status: str | None, limit: int, cursor: str | None
) -> tuple[list[Job], str | None]:
    query = select(Job).where(Job.created_by == owner_id)
    if status is not None:
        query = query.where(Job.status == status)
    if cursor is not None:
        query = query.where(tuple_(Job.created_at, Job.id) < _decode_cursor(cursor))
    query = query.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit + 1)
    items = list(await db.scalars(query))
    next_cursor = _encode_cursor(items[limit - 1]) if len(items) > limit else None
    return items[:limit], next_cursor


async def idempotency(db: AsyncSession, owner_id: str, key: str, request_hash: str) -> Job | None:
    # Serialize the first use even before either concurrent request has inserted a row.
    lock_bytes = hashlib.sha256(json.dumps([owner_id, key]).encode()).digest()[:8]
    lock_key = int.from_bytes(lock_bytes, signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
    row = (
        await db.execute(
            select(Idempotency.request_hash, Job)
            .join(Job, Job.id == Idempotency.job_id)
            .where(Idempotency.owner_id == owner_id, Idempotency.key == key, Job.created_by == owner_id)
        )
    ).one_or_none()
    if row is None:
        return None
    previous_hash, job = row
    if previous_hash != request_hash:
        raise Problem(422, "IDEMPOTENCY_KEY_REUSED")
    return job


async def create_job(
    db: AsyncSession,
    *,
    owner_id: str,
    key: str,
    request_hash: str,
    body,
    dataset_version: int,
    examples: list[dict[str, str]],
    mock: bool,
    total_steps: int,
    trace_id: str,
    traceparent: str | None,
) -> Job:
    job = Job(
        dataset_id=body.dataset_id,
        dataset_version=dataset_version,
        base_model=body.base_model,
        method=body.method,
        hyperparams=body.hyperparams.model_dump(mode="json"),
        note=body.note,
        examples_used=len(examples),
        examples=examples,
        mock=mock,
        status="queued",
        progress={
            "step": 0,
            "total_steps": total_steps,
            "epoch": 0.0,
            "loss": None,
            "val_loss": None,
            "gpu_mem_gb": None,
        },
        log=[],
        created_by=owner_id,
        trace_id=trace_id,
        traceparent=traceparent,
    )
    append_log(job, "info", "Задание добавлено в очередь")
    db.add(job)
    await db.flush()
    db.add(Idempotency(owner_id=owner_id, key=key, request_hash=request_hash, job_id=job.id))
    return job
