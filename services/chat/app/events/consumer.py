from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from app.db.models import Citation, ConsumedEvent, DeletedDocument, Message, now
from app.domain.orchestrator import document_locks


async def consume(session, event):
    if (
        event.get("specversion") != "1.0"
        or event.get("type") != "documents.deleted.v1"
        or not isinstance(event.get("data"), dict)
    ):
        raise ValueError("Invalid document deletion CloudEvent")
    document_id = event["data"]["document_id"]
    if not isinstance(document_id, str) or not document_id:
        raise ValueError("document_id required")
    inserted = await session.execute(
        insert(ConsumedEvent)
        .values(event_id=event["id"], consumed_at=now())
        .on_conflict_do_nothing(index_elements=[ConsumedEvent.event_id])
        .returning(ConsumedEvent.event_id)
    )
    if not inserted.scalar_one_or_none():
        return False
    await document_locks(session, [document_id])
    await session.execute(insert(DeletedDocument).values(document_id=document_id).on_conflict_do_nothing())
    affected = update(Citation).where(Citation.document_id == document_id).values(deleted=True)
    await session.execute(
        update(Message)
        .where(Message.id.in_(affected.returning(Citation.message_id).cte().select()))
        .values(degraded=True)
    )
    return True
