"""Folder hierarchy; mutations serialize with document assignments per space."""

from sqlalchemy import func, select

from app.db.models import Document, Folder, Space, now
from app.db.repository import visible
from app.domain.errors import Problem
from app.domain.service import actor, advisory_lock, emit, ensure_space


def require_space(user, space_id):
    if space_id not in user.spaces:
        raise Problem(403, "SPACE_FORBIDDEN")


def scoped(user):
    return (
        Folder.space_id.in_(user.spaces),
        Folder.space_id.in_(select(Space.id).where(Space.deleted.is_(False))),
    )


async def get_folder(session, user, folder_id, space_id=None):
    query = select(Folder).where(Folder.id == folder_id, *scoped(user))
    if space_id is not None:
        query = query.where(Folder.space_id == space_id)
    folder = await session.scalar(query.execution_options(populate_existing=True))
    if folder is None:
        raise Problem(404, "FOLDER_NOT_FOUND")
    return folder


def serialize(folder, count):
    return {
        "id": folder.id,
        "space_id": folder.space_id,
        "name": folder.name,
        "parent_id": folder.parent_id,
        "document_count": count,
        "created_at": folder.created_at.isoformat(),
        "updated_at": folder.updated_at.isoformat(),
    }


async def serialize_folder(session, user, folder):
    count = await session.scalar(
        select(func.count(Document.id)).where(Document.folder_id == folder.id, *visible(user))
    )
    return serialize(folder, count)


async def list_folders(session, user, space_id, parent_id):
    require_space(user, space_id)
    count = (
        select(func.count(Document.id))
        .where(Document.folder_id == Folder.id, *visible(user))
        .correlate(Folder)
        .scalar_subquery()
    )
    query = select(Folder, count).where(Folder.space_id == space_id, *scoped(user))
    if parent_id is not None:
        await get_folder(session, user, parent_id, space_id)
        query = query.where(Folder.parent_id == parent_id)
    rows = (await session.execute(query.order_by(Folder.name, Folder.id))).all()
    return {"items": [serialize(folder, total) for folder, total in rows]}


async def check_name(session, space_id, parent_id, name, excluding=None):
    duplicate = await session.scalar(
        select(Folder.id)
        .where(
            Folder.space_id == space_id,
            Folder.parent_id == parent_id,
            Folder.name == name,
            Folder.id != excluding if excluding is not None else True,
        )
        .limit(1)
    )
    if duplicate is not None:
        raise Problem(409, "FOLDER_EXISTS")


def emit_folder(session, kind, user, folder, trace_id):
    emit(
        session,
        f"documents.folder.{kind}.v1",
        {
            "folder_id": folder.id,
            "space_id": folder.space_id,
            "name": folder.name,
            "parent_id": folder.parent_id,
            "actor": actor(user),
            "occurred_at": now().isoformat(),
            "correlation_id": trace_id,
        },
        trace_id,
    )


async def create_folder(session, user, body, trace_id):
    await advisory_lock(session, f"space:{body.space_id}")
    await ensure_space(session, body.space_id)
    if body.parent_id is not None:
        await get_folder(session, user, body.parent_id, body.space_id)
    await check_name(session, body.space_id, body.parent_id, body.name)
    folder = Folder(space_id=body.space_id, name=body.name, parent_id=body.parent_id)
    session.add(folder)
    await session.flush()
    emit_folder(session, "created", user, folder, trace_id)
    return await serialize_folder(session, user, folder)


async def locked_folder(session, user, folder_id):
    folder = await get_folder(session, user, folder_id)
    await advisory_lock(session, f"space:{folder.space_id}")
    return await get_folder(session, user, folder_id)


async def update_folder(session, user, folder_id, changes):
    folder = await locked_folder(session, user, folder_id)
    parent_id = changes.get("parent_id", folder.parent_id)
    # Follow the prospective parent chain while the space mutation lock is held.
    ancestor = parent_id
    visited = {folder.id}
    while ancestor is not None:
        if ancestor in visited:
            raise Problem(409, "FOLDER_CYCLE")
        visited.add(ancestor)
        ancestor = (await get_folder(session, user, ancestor, folder.space_id)).parent_id
    name = changes.get("name", folder.name)
    await check_name(session, folder.space_id, parent_id, name, folder.id)
    folder.name, folder.parent_id = name, parent_id
    folder.updated_at = now()
    await session.flush()
    return await serialize_folder(session, user, folder)


async def delete_folder(session, user, folder_id, trace_id):
    folder = await locked_folder(session, user, folder_id)
    # All live documents block deletion, including documents hidden by document ACL.
    document = await session.scalar(
        select(Document.id)
        .where(
            Document.folder_id == folder.id,
            Document.space_id == folder.space_id,
            Document.deleted_at.is_(None),
        )
        .limit(1)
    )
    child = await session.scalar(
        select(Folder.id)
        .where(
            Folder.parent_id == folder.id,
            Folder.space_id == folder.space_id,
        )
        .limit(1)
    )
    if document is not None or child is not None:
        raise Problem(409, "FOLDER_NOT_EMPTY")
    emit_folder(session, "deleted", user, folder, trace_id)
    await session.delete(folder)
    await session.flush()
