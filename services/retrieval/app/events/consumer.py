from datetime import datetime

from app.api.schemas import ReindexHint
from app.db.repository import bump_revision, execute, reindex


async def consume(session, event):
    if event.get("specversion") != "1.0" or not isinstance(event.get("data"), dict):
        raise ValueError("Invalid CloudEvent")
    event_id, kind, data = event["id"], event["type"], event["data"]
    if not isinstance(event_id, str) or not event_id:
        raise ValueError("Invalid event ID")
    if kind not in {"documents.deleted.v1", "documents.metadata.updated.v1"}:
        raise ValueError("Unsupported event")
    # The deduplication marker and the projection commit in the same transaction.
    inserted = (await execute(session, """
        INSERT INTO consumed_events(event_id) VALUES (:id) ON CONFLICT DO NOTHING
        RETURNING event_id
    """, {"id": event_id})).scalar_one_or_none()
    if inserted is None:
        return False
    await bump_revision(session)
    document_id = data["document_id"]
    timestamp = datetime.fromisoformat(data["occurred_at"].replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("occurred_at must include a timezone")
    prior = (await execute(session, """
        SELECT event_at,is_deleted FROM document_metadata WHERE document_id=:doc
    """, {"doc": document_id})).mappings().one_or_none()
    if kind == "documents.deleted.v1":
        await execute(session, """
            INSERT INTO document_metadata(document_id,is_deleted,event_at)
            VALUES (:doc,true,:at)
            ON CONFLICT (document_id) DO UPDATE SET is_deleted=true,
              event_at=greatest(document_metadata.event_at,EXCLUDED.event_at),updated_at=now()
        """, {"doc": document_id, "at": timestamp})
        await execute(session, """
            UPDATE chunks SET is_deleted=true,updated_at=now() WHERE document_id=:doc
        """, {"doc": document_id})
        return True
    if prior and (prior["is_deleted"] or (prior["event_at"] and timestamp <= prior["event_at"])):
        return True
    changes = data["changes"]
    if not isinstance(changes, dict):
        raise ValueError("changes must be an object")
    hint = ReindexHint(document_id=document_id, **{
        key: changes[key] for key in ("space_id", "acl") if key in changes
    })
    await reindex(session, hint)
    await execute(session, """
        UPDATE document_metadata SET event_at=:at, updated_at=:at,
          doc_type=CASE WHEN :has_type THEN CAST(:doc_type AS text) ELSE doc_type END,
          language=CASE WHEN :has_language THEN CAST(:language AS text) ELSE language END
        WHERE document_id=:doc
    """, {"doc": document_id, "at": timestamp, "has_type": "doc_type" in changes,
          "doc_type": changes.get("doc_type"), "has_language": "language" in changes,
          "language": changes.get("language")})
    return True
