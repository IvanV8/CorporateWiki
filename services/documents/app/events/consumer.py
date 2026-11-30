from datetime import datetime

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db.models import ConsumedEvent, Document, Space, Version, now
from app.domain.errors import Problem

log = structlog.get_logger()

# Normalize pipeline stages to the existing public ProcessingStatus vocabulary.
STAGE_ALIASES = {
    "fetch": "queued",
    "parse": "parsing",
    "chunk": "chunking",
    "embed": "embedding",
    "write_index": "indexing",
    "swap": "swapping",
    "publish": "done",
}
STAGE_STATUSES = {
    "queued": "pending",
    "parsing": "parsing",
    "chunking": "chunking",
    "embedding": "embedding",
    "indexing": "embedding",
    "swapping": "embedding",
    "done": "embedding",
    "failed": "failed",
}


def event_time(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("occurred_at must include timezone")
    return result


async def consume(session, event):
    if event.get("specversion") != "1.0" or not isinstance(event.get("data"), dict):
        raise ValueError("Invalid CloudEvent")
    event_id, kind, data = event["id"], event["type"], event["data"]
    inserted = await session.execute(
        insert(ConsumedEvent)
        .values(event_id=event_id, consumed_at=now())
        .on_conflict_do_nothing(index_elements=[ConsumedEvent.event_id])
        .returning(ConsumedEvent.event_id)
    )
    if not inserted.scalar_one_or_none():
        return False
    if kind == "access.policy.changed.v1":
        await project_space(session, data)
        return True
    if kind not in {"ingest.completed.v1", "ingest.failed.v1", "ingest.stage.changed.v1"}:
        raise ValueError("Unsupported event type")
    if kind == "ingest.stage.changed.v1":
        raw_stage = data.get("stage")
        stage = STAGE_ALIASES.get(raw_stage, raw_stage) if isinstance(raw_stage, str) else None
        if stage not in STAGE_STATUSES:
            log.warning(
                "unknown_ingest_stage",
                event_id=event_id,
                stage=raw_stage,
                trace_id=event.get("correlationid"),
            )
            return True
        if not 0 <= data.get("progress", 0) <= 100:
            raise ValueError("Invalid ingest progress")
    # Shared document row lock makes the version swap and the read model atomic.
    document = await session.scalar(
        select(Document).where(Document.id == data["document_id"]).with_for_update()
    )
    if document is None:
        # Retry: publication can race with transaction visibility in upstream test tooling.
        raise Problem(404, "DOCUMENT_NOT_FOUND")
    if document.deleted_at:
        return True
    version = await session.scalar(
        select(Version)
        .where(Version.id == data["version_id"], Version.document_id == document.id)
        .with_for_update()
    )
    if version is None:
        raise Problem(404, "VERSION_NOT_FOUND")
    timestamp = event_time(data["occurred_at"])
    # A terminal result cannot be rolled back by late progress, or replayed terminal events.
    if version.status in {"ready", "archived"}:
        return True
    if version.event_at and timestamp <= version.event_at:
        return True
    if kind == "ingest.stage.changed.v1" and version.status == "failed":
        return True
    latest_no = await session.scalar(
        select(func.max(Version.version_no)).where(Version.document_id == document.id)
    )
    version.event_at = timestamp
    if kind == "ingest.completed.v1":
        current = (
            await session.get(Version, document.current_version_id) if document.current_version_id else None
        )
        if current and current.version_no > version.version_no:
            version.status = "archived"
            return True
        if version.parsed_md is None:
            raise ValueError("Content must be stored before ingest completion")
        await session.execute(
            update(Version)
            .where(Version.document_id == document.id, Version.is_current.is_(True))
            .values(is_current=False, status="archived")
        )
        await session.flush()
        # Only this event is allowed to set is_current=True.
        version.is_current = True
        version.status = "ready"
        if "page_count" in data:
            version.page_count = data["page_count"]
        document.current_version_id = version.id
        document.status = "ready"
        document.chunk_count = data["chunk_count"]
        document.published_at = now()
        if version.version_no == latest_no:
            document.processing = {
                "status": "ready",
                "stage": "done",
                "progress": 100,
                "job_id": data["job_id"],
                "updated_at": timestamp.isoformat(),
            }
        document.updated_at = now()
    elif kind == "ingest.failed.v1":
        version.status = "failed"
        if version.version_no == latest_no:
            document.status = "failed"
            document.processing = {
                "status": "failed",
                "stage": "failed",
                "job_id": data["job_id"],
                "error": data["error"]["message"],
                "updated_at": timestamp.isoformat(),
            }
            document.updated_at = now()
    else:
        version.status = STAGE_STATUSES[stage]
        if version.version_no == latest_no:
            # Keep a published document available while a newer version is processing.
            if not document.current_version_id:
                document.status = version.status
            document.processing = {
                "status": version.status,
                "stage": stage,
                "progress": data.get("progress", 0),
                "job_id": data["job_id"],
                "updated_at": timestamp.isoformat(),
            }
    await session.flush()
    return True


async def project_space(session, data):
    action = data.get("action")
    space_id = data.get("space_id")
    if not isinstance(space_id, str) or not space_id:
        raise ValueError("space_id required")
    if action == "space_created":
        space = data.get("space", {})
        slug = data.get("slug", space.get("slug", space_id))
        title = data.get("title", space.get("title", space_id))
        await session.execute(
            insert(Space)
            .values(id=space_id, slug=slug, title=title, doc_count=0)
            .on_conflict_do_update(
                index_elements=[Space.id], set_={"slug": slug, "title": title, "deleted": False}
            )
        )
    elif action == "space_deleted":
        # Keep the FK and the document history, but hide the deleted projection from the catalog.
        await session.execute(update(Space).where(Space.id == space_id).values(deleted=True))
