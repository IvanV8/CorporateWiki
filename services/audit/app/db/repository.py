from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert

from app.db.models import consumed_events, events
from app.domain.events import AuditEvent


def spaces_for(event):
    details = event.details
    values = details.get("space_ids", [])
    spaces = set(v for v in values if isinstance(v, str)) if isinstance(values, list) else set()
    for data in (details, details.get("changes", {}), details.get("previous", {})):
        if isinstance(data, dict) and isinstance(data.get("space_id"), str):
            spaces.add(data["space_id"])
    if event.entity_type == "space" and event.entity_id:
        spaces.add(event.entity_id)
    return sorted(spaces)


def month_bounds(at):
    start = at.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start, (start + timedelta(days=32)).replace(day=1)


async def ensure_partition(session, at):
    start, end = month_bounds(at)
    name = f"events_{start:%Y%m}"
    # Serialize DDL across workers; do not lock the parent on the normal insert path.
    if await session.scalar(text("SELECT to_regclass(:name)"), {"name": name}):
        return
    await session.execute(text("SELECT pg_advisory_xact_lock(8087)"))
    if not await session.scalar(text("SELECT to_regclass(:name)"), {"name": name}):
        await session.execute(
            text(
                f"CREATE TABLE {name} PARTITION OF events FOR VALUES FROM ('{start.isoformat()}') "
                f"TO ('{end.isoformat()}')"
            )
        )


async def append(session, event: AuditEvent):
    marker = await session.execute(
        insert(consumed_events)
        .values(event_id=event.event_id)
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(consumed_events.c.event_id)
    )
    if marker.scalar_one_or_none() is None:
        return False
    await ensure_partition(session, event.occurred_at)
    row = event.model_dump(exclude={"actor"})
    actor = event.actor
    spaces = spaces_for(event)
    document_id = event.details.get("document_id")
    if not spaces and document_id:
        # Some event schemas (ingest.failed) omit scope. Resolve only from this audit journal.
        spaces = await session.scalar(
            select(events.c.space_ids)
            .where(
                or_(
                    and_(events.c.entity_type == "document", events.c.entity_id == document_id),
                    events.c.details["document_id"].astext == document_id,
                ),
                events.c.space_ids.is_not(None),
                events.c.space_ids != [],
            )
            .order_by(events.c.occurred_at.desc())
            .limit(1)
        )
    if not spaces and (document_id or event.entity_type in {"document", "version", "session", "job"}):
        spaces = None
    row.update(
        actor_type=actor.type if actor else None,
        actor_id=actor.id if actor else None,
        actor_name=actor.display_name if actor else None,
        space_ids=spaces or ([] if spaces is not None else None),
    )
    await session.execute(
        insert(events).values(**row).on_conflict_do_nothing(index_elements=["event_id", "occurred_at"])
    )
    return True


def public(row):
    data = dict(row)
    data.pop("space_ids", None)
    actor_type, actor_id, actor_name = (data.pop(k) for k in ("actor_type", "actor_id", "actor_name"))
    if actor_type:
        data["actor"] = {"type": actor_type, "id": actor_id}
        if actor_name is not None:
            data["actor"]["display_name"] = actor_name
    return {k: v for k, v in data.items() if v is not None}


def query(principal, filters, cursor=None):
    # All spaces of a multi-space event must be authorized. Empty scope is never a wildcard.
    statement = select(events).where(events.c.space_ids.contained_by(principal.spaces))
    for key in ("actor_id", "action", "entity_type", "entity_id", "outcome"):
        if filters.get(key) is not None:
            statement = statement.where(events.c[key] == filters[key])
    if filters.get("from"):
        statement = statement.where(events.c.occurred_at >= filters["from"])
    if filters.get("to"):
        statement = statement.where(events.c.occurred_at <= filters["to"])
    if cursor:
        statement = statement.where(tuple_(events.c.occurred_at, events.c.event_id) < tuple_(*cursor))
    return statement.order_by(events.c.occurred_at.desc(), events.c.event_id.desc())


async def maintain(session, retention_days):
    current = datetime.now(UTC)
    for offset in (0, 32, 63):
        await ensure_partition(session, current.replace(day=1) + timedelta(days=offset))
    names = (
        await session.execute(
            text(
                "SELECT child.relname FROM pg_inherits i JOIN pg_class parent ON parent.oid=i.inhparent "
                "JOIN pg_class child ON child.oid=i.inhrelid WHERE parent.oid='events'::regclass"
            )
        )
    ).scalars()
    for name in names:
        if len(name) != 13 or not name.startswith("events_") or not name[7:].isdigit():
            continue
        start = datetime.strptime(name[7:], "%Y%m").replace(tzinfo=UTC)
        if month_bounds(start)[1] <= current - timedelta(days=retention_days):
            await session.execute(text(f"DROP TABLE {name}"))
