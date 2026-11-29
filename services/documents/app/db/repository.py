from sqlalchemy import and_, or_, select

from app.db.models import Document, Space
from app.domain.errors import Problem


def visible(user, include_deleted=False):
    # ACL predicates are part of every data query, including direct ids and batchResolve.
    conditions = [
        Document.space_id.in_(user.spaces),
        Document.space_id.in_(select(Space.id).where(Space.deleted.is_(False))),
    ]
    if not user.admin and not (user.service and user.id == "ingest"):
        published = and_(Document.status == "ready", Document.current_version_id.is_not(None))
        if include_deleted:
            published = or_(published, Document.deleted_at.is_not(None))
        conditions += [
            or_(Document.acl == [], Document.acl.overlap(list(user.roles + user.groups))),
            published,
        ]
    if not include_deleted:
        conditions.append(Document.deleted_at.is_(None))
    return conditions


async def get_document(session, user, document_id, lock=False):
    query = select(Document).where(Document.id == document_id, *visible(user, include_deleted=True))
    if lock:
        query = query.with_for_update()
    document = await session.scalar(query)
    if document is None:
        raise Problem(404, "DOCUMENT_NOT_FOUND")
    if document.deleted_at:
        raise Problem(410, "DOCUMENT_DELETED")
    return document
