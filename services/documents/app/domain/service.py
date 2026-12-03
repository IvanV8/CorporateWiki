import base64
import hashlib
import json
import re
from datetime import timedelta
from html.parser import HTMLParser

import structlog
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.clients.object_store import MAX_SIZE, URL_TTL
from app.db.models import Document, Idempotency, Outbox, Space, Upload, Version, new_id, now
from app.domain.errors import Problem

logger = structlog.get_logger()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def etag(document):
    return '"' + digest([document.updated_at.isoformat(), document.current_version_id]) + '"'


def safe_name(name):
    return re.sub(r"[^\w.\-]", "_", name.replace("\\", "/").split("/")[-1])[:200] or "file"


def cursor_encode(value):
    return base64.urlsafe_b64encode(canonical(value).encode()).decode().rstrip("=")


def cursor_decode(value):
    try:
        result = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (ValueError, UnicodeError) as exc:
        raise Problem(422, "INVALID_CURSOR") from exc


async def advisory_lock(session, value):
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:value, 0))"), {"value": value})


async def idempotent(session, scope, key, payload, action):
    await advisory_lock(session, f"idempotency:{scope}:{key}")
    fingerprint = digest(payload)
    existing = await session.get(Idempotency, (scope, key))
    if existing:
        if existing.request_hash != fingerprint:
            raise Problem(409, "IDEMPOTENCY_CONFLICT")
        return existing.response
    result = await action()
    session.add(Idempotency(scope=scope, key=key, request_hash=fingerprint, response=result))
    await session.flush()
    return result


async def ensure_space(session, space_id):
    result = await session.execute(
        insert(Space)
        .values(id=space_id, slug=space_id, title=space_id, doc_count=0)
        .on_conflict_do_nothing(index_elements=[Space.id])
        .returning(Space.id)
    )
    if result.scalar_one_or_none():
        logger.warning("unknown_space_created_lazily", space_id=space_id)
    if await session.scalar(select(Space.deleted).where(Space.id == space_id)):
        raise Problem(403, "SPACE_DELETED")


async def adjust_count(session, space_id, delta):
    await session.execute(update(Space).where(Space.id == space_id).values(doc_count=Space.doc_count + delta))


def emit(session, event_type, data, correlation_id):
    event_id = new_id()
    event = {
        "specversion": "1.0",
        "id": event_id,
        "source": "documents",
        "type": event_type,
        "time": now().isoformat(),
        "datacontenttype": "application/json",
        "data": data,
        "correlationid": correlation_id,
    }
    session.add(Outbox(id=event_id, event=event))


def actor(user):
    return {"type": "service" if user.service else "user", "id": user.id}


async def create_upload(session, store, user, body):
    upload_id = new_id()
    key = f"uploads/{upload_id}/{safe_name(body.file_name)}"
    expires = now() + timedelta(seconds=URL_TTL)
    url = await store.presign(key, body.mime, body.size_bytes)
    session.add(
        Upload(
            id=upload_id,
            key=key,
            file_name=safe_name(body.file_name),
            mime=body.mime,
            size_bytes=body.size_bytes,
            sha256=body.sha256,
            created_by=user.id,
            expires_at=expires,
        )
    )
    return {
        "upload_id": upload_id,
        "presigned_url": url,
        "method": "PUT",
        "expires_at": expires.isoformat(),
        "max_size": MAX_SIZE,
        "headers": {"Content-Type": body.mime, "Content-Length": str(body.size_bytes)},
    }


async def add_version(session, store, user, document, upload_id, change_summary, trace_id):
    # Space-wide lock also serializes dedup against parallel creates and metadata moves.
    await advisory_lock(session, f"space:{document.space_id}")
    upload = await session.scalar(
        select(Upload).where(Upload.id == upload_id, Upload.created_by == user.id).with_for_update()
    )
    if upload is None:
        raise Problem(422, "UPLOAD_NOT_FOUND")
    if upload.consumed_at:
        raise Problem(409, "UPLOAD_ALREADY_CONSUMED")
    if upload.expires_at <= now():
        raise Problem(422, "UPLOAD_EXPIRED")
    version_id = new_id()
    key = f"docs/{document.id}/{version_id}/{upload.file_name}"
    sha = await store.verify_and_copy(upload.key, key, upload.mime, upload.size_bytes, upload.sha256)
    duplicate = await session.scalar(
        select(Document.id)
        .join(Version, Version.document_id == Document.id)
        .where(Document.space_id == document.space_id, Document.deleted_at.is_(None), Version.sha256 == sha)
        .limit(1)
    )
    if duplicate:
        raise Problem(409, "DUPLICATE_CONTENT", existing_document_id=duplicate)
    number = (
        await session.scalar(select(func.max(Version.version_no)).where(Version.document_id == document.id))
        or 0
    ) + 1
    version = Version(
        id=version_id,
        document_id=document.id,
        version_no=number,
        sha256=sha,
        mime=upload.mime,
        size_bytes=upload.size_bytes,
        source_key=key,
        original_name=upload.file_name,
        created_by=user.id,
        change_summary=change_summary,
        status="pending",
        is_current=False,
    )
    session.add(version)
    upload.consumed_at = now()
    document.processing = {
        "status": "pending",
        "stage": "queued",
        "progress": 0,
        "updated_at": now().isoformat(),
    }
    document.updated_at = now()
    emit(
        session,
        "documents.version.created.v1",
        {
            "document_id": document.id,
            "version_id": version_id,
            "version_no": number,
            "space_id": document.space_id,
            "doc_type": document.doc_type,
            "title": document.title,
            "sha256": sha,
            "mime": upload.mime,
            "size_bytes": upload.size_bytes,
            "source_uri": f"s3://docs/{key}",
            "mode": "create" if number == 1 else "update",
            "previous_version_id": document.current_version_id,
            "acl": document.acl,
            "actor": actor(user),
            "occurred_at": now().isoformat(),
            "correlation_id": trace_id,
        },
        trace_id,
    )
    await session.flush()
    return {"document_id": document.id, "version_id": version_id, "version_no": number, "status": "pending"}


async def create_document(session, store, user, body, trace_id):
    if body.space_id not in user.spaces:
        raise Problem(403, "SPACE_FORBIDDEN")
    await advisory_lock(session, f"space:{body.space_id}")
    await ensure_space(session, body.space_id)
    if body.folder_id is not None:
        from app.domain.folders import get_folder

        await get_folder(session, user, body.folder_id, body.space_id)
    document_id = new_id()
    slug = re.sub(r"[^\w]+", "-", body.title.lower()).strip("-")[:120] or "document"
    document = Document(
        id=document_id,
        space_id=body.space_id,
        slug=f"{slug}-{document_id}",
        title=body.title,
        doc_type=body.doc_type,
        tags=body.tags,
        acl=body.acl,
        language=body.language,
        created_by=user.id,
        status="pending",
        owner={"id": user.id, "display_name": user.name or user.id},
        department=body.department,
        folder_id=body.folder_id,
    )
    session.add(document)
    await session.flush()
    result = await add_version(session, store, user, document, body.upload_id, body.change_summary, trace_id)
    await adjust_count(session, document.space_id, 1)
    result.pop("version_no")
    result["location"] = f"/v1/documents/{document.id}"
    return result


async def selected_version(session, document, version_no=None):
    query = select(Version).where(Version.document_id == document.id)
    if version_no is not None:
        query = query.where(Version.version_no == version_no)
    elif document.current_version_id:
        query = query.where(Version.id == document.current_version_id)
    else:
        query = query.order_by(Version.version_no.desc()).limit(1)
    version = await session.scalar(query)
    if version is None:
        raise Problem(404, "VERSION_NOT_FOUND")
    return version


async def serialize_document(session, document):
    version = await selected_version(session, document)
    result = {
        "id": document.id,
        "space_id": document.space_id,
        "slug": document.slug,
        "title": document.title,
        "doc_type": document.doc_type,
        "status": document.status,
        "current_version": version.version_no,
        "owner": document.owner,
        "department": document.department,
        "folder_id": document.folder_id,
        "tags": document.tags,
        "acl": document.acl,
        "language": document.language,
        "chunk_count": document.chunk_count,
        "created_by": document.created_by,
        "created_at": document.created_at.isoformat(),
        "updated_at": document.updated_at.isoformat(),
        "source": {
            "mime": version.mime,
            "size": version.size_bytes,
            "sha256": version.sha256,
            "original_name": version.original_name,
        },
    }
    if version.page_count is not None:
        result["page_count"] = version.page_count
    if document.published_at:
        result["published_at"] = document.published_at.isoformat()
    return result


def serialize_version(version):
    result = {
        "id": version.id,
        "document_id": version.document_id,
        "version_no": version.version_no,
        "sha256": version.sha256,
        "mime": version.mime,
        "size": version.size_bytes,
        "status": version.status,
        "is_current": version.is_current,
        "change_summary": version.change_summary,
        "created_by": version.created_by,
        "created_at": version.created_at.isoformat(),
    }
    if version.page_count is not None:
        result["page_count"] = version.page_count
    return result


def reference(document):
    return {
        "document_id": document.id,
        "accessible": True,
        "title": document.title,
        "slug": document.slug,
        "space_id": document.space_id,
        "status": document.status,
    }


async def patch_metadata(session, user, document, changes, if_match, trace_id):
    if if_match != etag(document):
        raise Problem(412, "ETAG_MISMATCH")
    previous = {"space_id": document.space_id, "acl": document.acl}
    folder_explicit = "folder_id" in changes
    changes = {key: value for key, value in changes.items() if getattr(document, key) != value}
    if not changes:
        return
    new_space = changes.get("space_id", document.space_id)
    if new_space not in user.spaces:
        raise Problem(403, "SPACE_FORBIDDEN")
    for space_id in sorted({document.space_id, new_space}):
        await advisory_lock(session, f"space:{space_id}")
    target_folder = changes.get("folder_id", document.folder_id)
    if new_space != document.space_id and not folder_explicit and document.folder_id is not None:
        # A folder belongs to its original space; moving a document leaves that folder.
        changes["folder_id"] = None
        target_folder = None
    if target_folder is not None:
        from app.domain.folders import get_folder

        await get_folder(session, user, target_folder, new_space)
    if new_space != document.space_id:
        await ensure_space(session, new_space)
        hashes = select(Version.sha256).where(Version.document_id == document.id)
        duplicate = await session.scalar(
            select(Document.id)
            .join(Version, Version.document_id == Document.id)
            .where(Document.space_id == new_space, Document.deleted_at.is_(None), Version.sha256.in_(hashes))
            .limit(1)
        )
        if duplicate:
            raise Problem(409, "DUPLICATE_CONTENT", existing_document_id=duplicate)
        await adjust_count(session, document.space_id, -1)
        await adjust_count(session, new_space, 1)
    for key, value in changes.items():
        setattr(document, key, value)
    document.updated_at = now()
    emit(
        session,
        "documents.metadata.updated.v1",
        {
            "document_id": document.id,
            "changes": changes,
            "previous": previous,
            "requires_reindex": "space_id" in changes or "acl" in changes,
            "actor": actor(user),
            "occurred_at": now().isoformat(),
            "correlation_id": trace_id,
        },
        trace_id,
    )


async def delete_document(session, user, document, trace_id):
    await advisory_lock(session, f"space:{document.space_id}")
    document.deleted_at = document.updated_at = now()
    document.status = "deleted"
    purge = now() + timedelta(days=30)
    await adjust_count(session, document.space_id, -1)
    versions = list(await session.scalars(select(Version.id).where(Version.document_id == document.id)))
    emit(
        session,
        "documents.deleted.v1",
        {
            "document_id": document.id,
            "space_id": document.space_id,
            "version_ids": versions,
            "reason": "user_request",
            "purge_after": purge.isoformat(),
            "actor": actor(user),
            "occurred_at": now().isoformat(),
            "correlation_id": trace_id,
        },
        trace_id,
    )
    return {"document_id": document.id, "status": "deleted", "purge_at": purge.isoformat()}


def validate_anchors(content):
    # The parser supplies offsets and markup; documents only verifies their consistency.
    class IdCollector(HTMLParser):
        def __init__(self):
            super().__init__()
            self.ids = set()

        def handle_starttag(self, tag, attrs):
            self.ids.update(value for key, value in attrs if key == "id" and value is not None)

    parser = IdCollector()
    parser.feed(content.markdown)
    anchors = [item.anchor for item in content.chunk_anchors]

    def toc_anchors(nodes):
        for node in nodes:
            yield node.anchor
            yield from toc_anchors(node.children)

    for anchor in anchors + list(toc_anchors(content.toc)):
        name = anchor.removeprefix("#")
        if not name or name not in parser.ids:
            raise Problem(422, "ANCHOR_NOT_FOUND", anchor)
