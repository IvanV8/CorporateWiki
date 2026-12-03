from dataclasses import replace
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response
from sqlalchemy import and_, case, func, or_, select

from app.api.auth import Principal, authenticate, require_admin
from app.api.schemas import (
    BatchResolve,
    CreateDocument,
    CreateFolder,
    CreateVersion,
    ParsedContent,
    PatchDocument,
    PatchFolder,
    Status,
    UploadRequest,
)
from app.db.models import Document, Link, Space, Version
from app.db.repository import get_document as get_scoped_document
from app.db.repository import visible
from app.domain import folders, service
from app.domain.errors import Problem

router = APIRouter()
User = Annotated[Principal, Depends(authenticate)]
Limit = Annotated[int, Query(ge=1, le=100)]
DocumentId = Annotated[str, Path(alias="documentId")]
VersionNo = Annotated[int, Path(alias="versionNo", ge=1)]
IdempotencyKey = Annotated[UUID, Header(alias="Idempotency-Key")]


async def session(request: Request):
    async with request.app.state.sessions() as db:
        async with db.begin():
            yield db


DB = Annotated[object, Depends(session, scope="function")]


@router.post("/v1/uploads", status_code=201, operation_id="documents.createUpload")
async def create_upload(request: Request, body: UploadRequest, user: User, db: DB, key: IdempotencyKey):
    require_admin(user)
    return await service.idempotent(
        db,
        f"{user.id}:uploads",
        str(key),
        body.model_dump(mode="json"),
        lambda: service.create_upload(db, request.app.state.object_store, user, body),
    )


@router.post("/v1/documents", status_code=202, operation_id="documents.createDocument")
async def create_document(request: Request, body: CreateDocument, user: User, db: DB, key: IdempotencyKey):
    require_admin(user)
    if body.space_id not in user.spaces:
        raise Problem(403, "SPACE_FORBIDDEN")
    return await service.idempotent(
        db,
        f"{user.id}:documents",
        str(key),
        body.model_dump(mode="json"),
        lambda: service.create_document(
            db, request.app.state.object_store, user, body, request.state.trace_id
        ),
    )


@router.get("/v1/documents", operation_id="documents.listDocuments")
async def list_documents(
    user: User,
    db: DB,
    limit: Limit = 20,
    cursor: str | None = None,
    space_id: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    status: Status | None = None,
    tag: str | None = None,
    folder_id: str | None = None,
    department: str | None = None,
    sort: Literal["updated_at:desc", "title:asc", "created_at:desc"] = "updated_at:desc",
):
    query = select(Document).where(*visible(user))
    if folder_id is not None:
        query = query.where(Document.folder_id == folder_id)
    if department is not None:
        query = query.where(Document.department == department)
    if space_id is not None:
        query = query.where(Document.space_id == space_id)
    if q:
        query = query.where(
            func.to_tsvector("russian", Document.title).op("@@")(func.plainto_tsquery("russian", q))
        )
    if status:
        query = query.where(Document.status == status)
    if tag is not None:
        query = query.where(Document.tags.contains([tag]))
    field_name, direction = sort.split(":")
    field = getattr(Document, field_name)
    filters = service.digest([space_id, q, status, tag, sort])
    if folder_id is not None or department is not None:
        filters = service.digest([filters, folder_id, department])
    if cursor is not None:
        data = service.cursor_decode(cursor)
        try:
            if data["filters"] != filters or not isinstance(data["id"], str):
                raise ValueError()
            value = data["value"] if field_name == "title" else datetime.fromisoformat(data["value"])
            if field_name == "title" and not isinstance(value, str):
                raise ValueError()
        except (KeyError, ValueError, TypeError) as exc:
            raise Problem(422, "INVALID_CURSOR") from exc
        comparison = field > value if direction == "asc" else field < value
        query = query.where(or_(comparison, and_(field == value, Document.id > data["id"])))
    query = query.order_by(field.asc() if direction == "asc" else field.desc(), Document.id.asc()).limit(
        limit + 1
    )
    rows = list(await db.scalars(query))
    result = {"items": [await service.serialize_document(db, doc) for doc in rows[:limit]]}
    if len(rows) > limit:
        last = rows[limit - 1]
        value = getattr(last, field_name)
        result["next_cursor"] = service.cursor_encode(
            {
                "filters": filters,
                "id": last.id,
                "value": value if isinstance(value, str) else value.isoformat(),
            }
        )
    return result


@router.get("/v1/documents/{documentId}", operation_id="documents.getDocument")
async def get_document(document_id: DocumentId, user: User, db: DB, response: Response):
    document = await get_scoped_document(db, user, document_id)
    response.headers["ETag"] = service.etag(document)
    return await service.serialize_document(db, document)


@router.patch("/v1/documents/{documentId}", operation_id="documents.updateDocumentMetadata")
async def patch_document(
    request: Request,
    document_id: DocumentId,
    body: PatchDocument,
    user: User,
    db: DB,
    response: Response,
    if_match: Annotated[str, Header(alias="If-Match")],
):
    require_admin(user)
    document = await get_scoped_document(db, user, document_id, lock=True)
    await service.patch_metadata(
        db, user, document, body.model_dump(exclude_unset=True), if_match, request.state.trace_id
    )
    await db.flush()
    response.headers["ETag"] = service.etag(document)
    return await service.serialize_document(db, document)


@router.delete("/v1/documents/{documentId}", status_code=202, operation_id="documents.deleteDocument")
async def delete_document(request: Request, document_id: DocumentId, user: User, db: DB):
    require_admin(user)
    document = await get_scoped_document(db, user, document_id, lock=True)
    return await service.delete_document(db, user, document, request.state.trace_id)


@router.get("/v1/documents/{documentId}/content", operation_id="documents.getDocumentContent")
async def get_content(
    document_id: DocumentId,
    user: User,
    db: DB,
    response: Response,
    version: Annotated[int | None, Query(ge=1)] = None,
):
    document = await get_scoped_document(db, user, document_id)
    selected = await service.selected_version(db, document, version)
    if not user.admin and selected.status not in {"ready", "archived"}:
        raise Problem(404, "CONTENT_NOT_FOUND")
    if selected.parsed_md is None:
        raise Problem(404, "CONTENT_NOT_FOUND")
    etag = '"' + selected.content_hash + '"'
    response.headers["ETag"] = etag
    return {
        "document_id": document.id,
        "version_no": selected.version_no,
        "title": document.title,
        "markdown": selected.parsed_md,
        "toc": selected.toc,
        "chunks": selected.anchors,
        "etag": etag,
    }


@router.get("/v1/documents/{documentId}/versions", operation_id="documents.listVersions")
async def list_versions(
    document_id: DocumentId, user: User, db: DB, limit: Limit = 20, cursor: str | None = None
):
    await get_scoped_document(db, user, document_id)
    query = select(Version).where(Version.document_id == document_id)
    if not user.admin:
        query = query.where(Version.status.in_(["ready", "archived"]))
    if cursor is not None:
        data = service.cursor_decode(cursor)
        if data.get("document_id") != document_id or type(data.get("number")) is not int:
            raise Problem(422, "INVALID_CURSOR")
        query = query.where(Version.version_no < data["number"])
    rows = list(await db.scalars(query.order_by(Version.version_no.desc()).limit(limit + 1)))
    result = {"items": [service.serialize_version(row) for row in rows[:limit]]}
    if len(rows) > limit:
        result["next_cursor"] = service.cursor_encode(
            {"document_id": document_id, "number": rows[limit - 1].version_no}
        )
    return result


@router.post("/v1/documents/{documentId}/versions", status_code=202, operation_id="documents.createVersion")
async def create_version(
    request: Request, document_id: DocumentId, body: CreateVersion, user: User, db: DB, key: IdempotencyKey
):
    require_admin(user)

    # Obtain the idempotency lock before the document lock for consistent lock ordering.
    async def action():
        document = await get_scoped_document(db, user, document_id, lock=True)
        return await service.add_version(
            db,
            request.app.state.object_store,
            user,
            document,
            body.upload_id,
            body.change_summary,
            request.state.trace_id,
        )

    # Recheck authorization even when replaying a stored result.
    await get_scoped_document(db, user, document_id)
    return await service.idempotent(
        db, f"{user.id}:versions:{document_id}", str(key), body.model_dump(mode="json"), action
    )


@router.get("/v1/documents/{documentId}/versions/{versionNo}", operation_id="documents.getVersion")
async def get_version(document_id: DocumentId, version_no: VersionNo, user: User, db: DB):
    document = await get_scoped_document(db, user, document_id)
    version = await service.selected_version(db, document, version_no)
    if not user.admin and version.status not in {"ready", "archived"}:
        raise Problem(404, "VERSION_NOT_FOUND")
    return service.serialize_version(version)


@router.get("/v1/documents/{documentId}/status", operation_id="documents.getDocumentStatus")
async def processing_status(document_id: DocumentId, user: User, db: DB):
    require_admin(user)
    document = await get_scoped_document(db, user, document_id)
    return {"document_id": document.id, "status": document.status, **document.processing}


@router.get("/v1/documents/{documentId}/related", operation_id="documents.getRelated")
async def related(request: Request, document_id: DocumentId, user: User, db: DB, limit: Limit = 20):
    document = await get_scoped_document(db, user, document_id)
    cache = request.app.state.related_cache
    cache_key = service.digest(
        [document.id, service.etag(document), user.id, user.roles, user.groups, user.spaces, limit]
    )
    cached = cache.get(cache_key)
    if cached is not None:
        candidates = dict(cached)
        # Never trust cached visibility, even within one token TTL.
        rows = await db.scalars(select(Document).where(*visible(user), Document.id.in_(candidates)))
        refs = {row.id: service.reference(row) for row in rows}
        return {"items": [{**refs[doc_id], "score": weight} for doc_id, weight in cached if doc_id in refs]}
    links = select(Link.to_document_id).where(Link.from_document_id == document.id)
    shared_tags = Document.tags.overlap(document.tags)
    linked = Document.id.in_(links)
    same_space = Document.space_id == document.space_id
    score = case((linked, 4), else_=0) + case((shared_tags, 2), else_=0) + case((same_space, 1), else_=0)
    rows = (
        await db.execute(
            select(Document, score.label("score"))
            .where(*visible(user), Document.id != document.id, or_(linked, shared_tags, same_space))
            .order_by(score.desc(), Document.updated_at.desc(), Document.id)
            .limit(limit)
        )
    ).all()
    cache.put(cache_key, [(row.id, float(weight)) for row, weight in rows], ttl=600)
    return {"items": [{**service.reference(row), "score": float(weight)} for row, weight in rows]}


@router.get("/v1/documents/{documentId}/backlinks", operation_id="documents.getBacklinks")
async def backlinks(document_id: DocumentId, user: User, db: DB):
    await get_scoped_document(db, user, document_id)
    rows = await db.scalars(
        select(Document)
        .where(
            *visible(user),
            Document.id.in_(select(Link.from_document_id).where(Link.to_document_id == document_id)),
        )
        .order_by(Document.id)
    )
    return {"items": [service.reference(row) for row in rows]}


@router.post("/v1/documents:batchResolve", operation_id="documents.batchResolve")
async def batch_resolve(request: Request, body: BatchResolve, user: User, db: DB):
    rows = await db.scalars(select(Document).where(*visible(user), Document.id.in_(body.document_ids)))
    cache = request.app.state.reference_cache
    resolved = {}
    for row in rows:
        cache_key = (row.id, service.etag(row), row.status)
        value = cache.get(cache_key)
        if value is None:
            value = service.reference(row)
            cache.put(cache_key, value, ttl=300)
        resolved[row.id] = value
    return {
        "items": [
            resolved.get(doc_id, {"document_id": doc_id, "accessible": False}) for doc_id in body.document_ids
        ]
    }


@router.get("/v1/folders", operation_id="documents.listFolders")
async def list_folders(user: User, db: DB, space_id: str, parent_id: str | None = None):
    return await folders.list_folders(db, user, space_id, parent_id)


@router.post("/v1/folders", status_code=201, operation_id="documents.createFolder")
async def create_folder(request: Request, body: CreateFolder, user: User, db: DB, key: IdempotencyKey):
    require_admin(user)
    folders.require_space(user, body.space_id)
    return await service.idempotent(
        db, f"{user.id}:folders", str(key), body.model_dump(mode="json"),
        lambda: folders.create_folder(db, user, body, request.state.trace_id),
    )


@router.patch("/v1/folders/{folderId}", operation_id="documents.updateFolder")
async def update_folder(
    folder_id: Annotated[str, Path(alias="folderId")], body: PatchFolder, user: User, db: DB,
):
    require_admin(user)
    return await folders.update_folder(db, user, folder_id, body.model_dump(exclude_unset=True))


@router.delete("/v1/folders/{folderId}", status_code=204, operation_id="documents.deleteFolder")
async def delete_folder(
    request: Request, folder_id: Annotated[str, Path(alias="folderId")], user: User, db: DB,
):
    require_admin(user)
    await folders.delete_folder(db, user, folder_id, request.state.trace_id)
    return Response(status_code=204)


@router.get("/v1/spaces", operation_id="documents.listSpaces")
async def list_spaces(user: User, db: DB):
    # Count only visible documents, so the projection does not reveal private or failed documents.
    count = (
        select(func.count(Document.id)).where(Document.space_id == Space.id, *visible(user)).correlate(Space)
    )
    rows = (
        await db.execute(
            select(Space, count.scalar_subquery())
            .where(Space.id.in_(user.spaces), Space.deleted.is_(False))
            .order_by(Space.id)
        )
    ).all()
    return {
        "items": [
            {"id": space.id, "slug": space.slug, "title": space.title, "doc_count": total}
            for space, total in rows
        ]
    }


@router.put(
    "/internal/v1/documents/{documentId}/versions/{versionNo}/content",
    status_code=204,
    include_in_schema=False,
)
async def put_content(
    request: Request, document_id: DocumentId, version_no: VersionNo, body: ParsedContent, user: User, db: DB
):
    if not user.service or user.id != "ingest":
        raise Problem(403, "INGEST_SERVICE_REQUIRED")
    if request.app.state.settings.auth_dev_mode and request.headers.get("X-Dev-Service") is not None:
        # Scope dev ingest to this document only; retain the normal SQL visibility checks.
        space_id = await db.scalar(
            select(Document.space_id).where(Document.id == document_id).with_for_update()
        )
        user = replace(user, spaces=(space_id,) if space_id is not None else ())
    document = await get_scoped_document(db, user, document_id, lock=True)
    version = await service.selected_version(db, document, version_no)
    service.validate_anchors(body)
    payload = body.model_dump(mode="json", exclude_none=True)
    content_hash = service.digest(payload)
    if version.content_hash == content_hash:
        return Response(status_code=204)
    if version.status in {"ready", "archived"}:
        raise Problem(409, "PUBLISHED_CONTENT_IMMUTABLE")
    version.parsed_md = body.markdown
    version.toc = payload["toc"]
    version.anchors = payload["chunk_anchors"]
    version.page_count = body.page_count
    version.content_hash = content_hash
    return Response(status_code=204)
