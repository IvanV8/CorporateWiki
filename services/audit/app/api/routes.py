import asyncio
import base64
import json
from datetime import datetime
from typing import Annotated
from uuid import uuid4

import structlog
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import AwareDatetime
from sqlalchemy import func, insert, select, text

from app.api.auth import Principal, Problem, admin
from app.db.models import events, export_jobs
from app.db.repository import public, query
from app.domain.events import AuditEvent, AuditEventPage, Batch, EntityType, IngestResult, Outcome
from app.domain.exports import csv_stream

router = APIRouter()
Admin = Annotated[Principal, Depends(admin)]


def period(start, end):
    if start and end and start > end:
        raise Problem(422, "INVALID_PERIOD")


def decode_cursor(value):
    try:
        if len(value) > 4096:
            raise ValueError()
        timestamp, event_id = json.loads(base64.urlsafe_b64decode(value.encode()).decode())
        parsed = datetime.fromisoformat(timestamp)
        if parsed.tzinfo is None or not isinstance(event_id, str):
            raise ValueError()
        return parsed, event_id
    except (ValueError, TypeError, UnicodeError):
        raise Problem(422, "INVALID_CURSOR") from None


def encode_cursor(row):
    return base64.urlsafe_b64encode(
        json.dumps([row["occurred_at"].isoformat(), row["event_id"]]).encode()
    ).decode()


@router.get("/healthz", operation_id="audit.healthz")
async def healthz():
    return {"status": "ok"}


@router.get("/readyz", operation_id="audit.readyz")
async def readyz(request: Request):
    try:
        async with asyncio.timeout(4):
            async with request.app.state.sessions() as session:
                await session.execute(select(events.c.event_id).limit(0))
                await session.execute(text("SELECT 1 FROM consumed_events LIMIT 0"))
            worker = request.app.state.worker
            if not worker.connected or not worker.nc or not worker.nc.is_connected:
                raise ValueError("Bus unavailable")
            await asyncio.to_thread(worker.retry.depths)
    except Exception:
        raise Problem(503, "NOT_READY") from None
    return {"status": "ready"}


@router.get("/metrics", operation_id="audit.metrics")
async def metrics():
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})


@router.get(
    "/v1/events",
    operation_id="audit.listEvents",
    response_model=AuditEventPage,
    response_model_exclude_none=True,
)
async def list_events(
    request: Request,
    principal: Admin,
    actor_id: str | None = None,
    action: str | None = None,
    entity_type: EntityType | None = None,
    entity_id: str | None = None,
    outcome: Outcome | None = None,
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    period(start, end)
    filters = {
        "actor_id": actor_id,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "outcome": outcome,
        "from": start,
        "to": end,
    }
    statement = query(principal, filters, decode_cursor(cursor) if cursor else None).limit(limit + 1)
    async with request.app.state.sessions() as session:
        rows = (await session.execute(statement)).mappings().all()
    body = {"items": [public(row) for row in rows[:limit]]}
    if len(rows) > limit:
        body["next_cursor"] = encode_cursor(rows[limit - 1])
    return body


# Static export route must precede /{eventId}.
@router.get("/v1/events/export", operation_id="audit.exportEvents")
async def export_events(
    request: Request,
    principal: Admin,
    start: Annotated[AwareDatetime, Query(alias="from")],
    end: Annotated[AwareDatetime, Query(alias="to")],
):
    period(start, end)
    statement = query(principal, {"from": start, "to": end})
    async with request.app.state.sessions() as session, session.begin():
        count = await session.scalar(select(func.count()).select_from(statement.limit(50001).subquery()))
        if count > 50000:
            export_id = str(uuid4())
            key = f"exports/{export_id}.csv"
            worker = request.app.state.exports
            body = {"export_id": export_id}
            try:
                body["download_url"] = await asyncio.to_thread(worker.url, key)
            except Exception as exc:
                # Storage outages must not prevent a durable export job from being queued.
                structlog.get_logger().warning(
                    "audit_export_url_unavailable",
                    trace_id=request.state.trace_id,
                    error=type(exc).__name__,
                )
            await session.execute(
                insert(export_jobs).values(
                    id=export_id,
                    status="queued",
                    file_key=key,
                    filters={"from": start.isoformat(), "to": end.isoformat(), "spaces": principal.spaces},
                )
            )
            return JSONResponse(body, status_code=202)
    return StreamingResponse(
        csv_stream(request.app.state.sessions, statement),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="audit.csv"'},
    )


@router.get(
    "/v1/events/{eventId}",
    operation_id="audit.getEvent",
    response_model=AuditEvent,
    response_model_exclude_none=True,
)
async def get_event(eventId: str, request: Request, principal: Admin):
    async with request.app.state.sessions() as session:
        row = (
            (await session.execute(query(principal, {}).where(events.c.event_id == eventId)))
            .mappings()
            .first()
        )
    if row is None:
        raise Problem(404, "EVENT_NOT_FOUND")
    return public(row)


@router.post(
    "/internal/v1/events", operation_id="audit.ingestEvents", status_code=202, response_model=IngestResult
)
async def ingest_events(body: Batch, request: Request, principal: Admin):
    # Validate the entire batch before performing writes.
    from app.db.repository import spaces_for

    if any(not set(spaces_for(event)).issubset(principal.spaces) for event in body.events):
        raise Problem(403, "SPACE_FORBIDDEN")
    accepted = duplicated = 0
    for event in body.events:
        if await request.app.state.worker.accept(event):
            accepted += 1
        else:
            duplicated += 1
    return {"accepted": accepted, "duplicated": duplicated}
