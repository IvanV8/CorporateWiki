from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, Index, Integer, MetaData, String, Table, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

metadata = MetaData()


def now():
    return datetime.now(UTC)


events = Table(
    "events",
    metadata,
    Column("event_id", String, primary_key=True),
    Column("occurred_at", DateTime(timezone=True), primary_key=True),
    *[
        Column(name, String, nullable=name not in {"action", "outcome"})
        for name in (
            "source",
            "action",
            "entity_type",
            "entity_id",
            "actor_type",
            "actor_id",
            "actor_name",
            "outcome",
            "request_id",
            "trace_id",
            "ip",
            "user_agent",
            "correlation_id",
        )
    ],
    Column("details", JSONB, nullable=False),
    # NULL means a scoped event with unknown scope; it is never readable.
    Column("space_ids", ARRAY(String), nullable=True),
    postgresql_partition_by="RANGE (occurred_at)",
)
Index("ix_events_time", events.c.occurred_at.desc(), events.c.event_id.desc())
Index("ix_events_entity", events.c.entity_type, events.c.entity_id)
Index("ix_events_actor", events.c.actor_id)
Index("ix_events_action", events.c.action)
Index("ix_events_spaces", events.c.space_ids, postgresql_using="gin")
consumed_events = Table(
    "consumed_events",
    metadata,
    Column("event_id", String, primary_key=True),
    Column("consumed_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
export_jobs = Table(
    "export_jobs",
    metadata,
    Column("id", String, primary_key=True),
    Column("status", String, nullable=False),
    Column("file_key", String, nullable=False),
    Column("rows", Integer),
    Column("filters", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
)
