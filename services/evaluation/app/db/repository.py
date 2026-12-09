import base64
import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Idempotency, ResultCase, Run, now
from app.domain.errors import Problem
from app.domain.scoring import TERMINAL_STATUSES


async def get_run(db: AsyncSession, owner_id: str, run_id: str, *, lock: bool = False) -> Run:
    query = select(Run).where(Run.id == run_id, Run.created_by == owner_id)
    if lock:
        query = query.with_for_update()
    run = None if "\x00" in run_id else await db.scalar(query)
    if run is None:
        raise Problem(404, "RUN_NOT_FOUND")
    return run


def _encode_run_cursor(run: Run) -> str:
    payload = json.dumps([run.created_at.isoformat(), run.id]).encode()
    return base64.urlsafe_b64encode(payload).decode()


def _decode_run_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        payload = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(payload, list) or len(payload) != 2 or not all(isinstance(s, str) for s in payload):
            raise ValueError()
        timestamp, run_id = payload
        at = datetime.fromisoformat(timestamp)
        if at.tzinfo is None or str(UUID(run_id)) != run_id:
            raise ValueError()
        return at.astimezone(UTC), run_id
    except (ValueError, OverflowError) as exc:
        raise Problem(422, "INVALID_CURSOR") from exc


async def list_runs(
    db: AsyncSession, owner_id: str, status: str | None, limit: int, cursor: str | None
) -> tuple[list[Run], str | None]:
    query = select(Run).where(Run.created_by == owner_id)
    if status is not None:
        query = query.where(Run.status == status)
    if cursor is not None:
        query = query.where(tuple_(Run.created_at, Run.id) < _decode_run_cursor(cursor))
    runs = list(await db.scalars(query.order_by(Run.created_at.desc(), Run.id.desc()).limit(limit + 1)))
    next_cursor = _encode_run_cursor(runs[limit - 1]) if len(runs) > limit else None
    return runs[:limit], next_cursor


async def idempotency(db: AsyncSession, owner_id: str, key: str, request_hash: str) -> Run | None:
    lock_bytes = hashlib.sha256(json.dumps([owner_id, key]).encode()).digest()[:8]
    lock_key = int.from_bytes(lock_bytes, signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
    row = (
        await db.execute(
            select(Idempotency.request_hash, Run)
            .join(Run)
            .where(Idempotency.owner_id == owner_id, Idempotency.key == key, Run.created_by == owner_id)
        )
    ).one_or_none()
    if row is None:
        return None
    previous_hash, run = row
    if previous_hash != request_hash:
        raise Problem(422, "IDEMPOTENCY_KEY_REUSED")
    return run


async def create_run(
    db: AsyncSession,
    *,
    owner_id: str,
    key: str,
    request_hash: str,
    dataset_id: str,
    dataset_version: int,
    baseline_model: str,
    candidate_model: str,
    note: str | None,
    examples: list[dict[str, str | None]],
    trace_id: str,
    traceparent: str | None,
) -> Run:
    run = Run(
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        baseline_model=baseline_model,
        candidate_model=candidate_model,
        note=note,
        examples=examples,
        status="queued",
        progress={"completed": 0, "total": len(examples)},
        created_by=owner_id,
        trace_id=trace_id,
        traceparent=traceparent,
    )
    db.add(run)
    await db.flush()
    db.add(Idempotency(owner_id=owner_id, key=key, request_hash=request_hash, run_id=run.id))
    return run


async def cancel_run(db: AsyncSession, owner_id: str, run_id: str) -> Run:
    run = await get_run(db, owner_id, run_id, lock=True)
    if run.status in TERMINAL_STATUSES:
        raise Problem(409, "RUN_NOT_CANCELLABLE")
    run.status = "cancelled"
    run.finished_at = now()
    run.next_case_at = None
    run.progress = {**run.progress, "current_question": None}
    return run


def _owned_cases(owner_id: str, run_id: str):
    return (
        select(ResultCase)
        .join(Run)
        .where(Run.id == run_id, Run.created_by == owner_id)
        .order_by(ResultCase.position)
    )


def _decode_result_cursor(cursor: str) -> int:
    try:
        position = int(cursor)
        if str(position) != cursor or not 1 <= position <= 1000:
            raise ValueError()
        return position
    except ValueError as exc:
        raise Problem(422, "INVALID_CURSOR") from exc


async def list_results(
    db: AsyncSession,
    owner_id: str,
    run_id: str,
    verdict: str | None,
    limit: int,
    cursor: str | None,
) -> tuple[list[ResultCase], str | None]:
    await get_run(db, owner_id, run_id)
    query = _owned_cases(owner_id, run_id)
    if verdict is not None:
        query = query.where(ResultCase.verdict == verdict)
    if cursor is not None:
        query = query.where(ResultCase.position > _decode_result_cursor(cursor))
    cases = list(await db.scalars(query.limit(limit + 1)))
    next_cursor = str(cases[limit - 1].position) if len(cases) > limit else None
    return cases[:limit], next_cursor


async def list_cases_after(
    db: AsyncSession, owner_id: str, run_id: str, after_position: int, through_position: int
) -> list[ResultCase]:
    query = _owned_cases(owner_id, run_id).where(
        ResultCase.position > after_position, ResultCase.position <= through_position
    )
    return list(await db.scalars(query))
