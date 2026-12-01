"""Partitioned append-only audit journal and global deduplication ledger."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_audit"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("consumed_events", sa.Column("event_id", sa.String(), primary_key=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table("events",
        sa.Column("event_id", sa.String(), primary_key=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), primary_key=True),
        *[sa.Column(name, sa.String(), nullable=name not in {"action", "outcome"}) for name in (
            "source", "action", "entity_type", "entity_id", "actor_type", "actor_id", "actor_name",
            "outcome", "request_id", "trace_id", "ip", "user_agent", "correlation_id")],
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.Column("space_ids", postgresql.ARRAY(sa.String()), nullable=True),
        sa.CheckConstraint("outcome IN ('success','failure','denied')", name="ck_events_outcome"),
        postgresql_partition_by="RANGE (occurred_at)")
    op.execute("CREATE INDEX ix_events_time ON events (occurred_at DESC, event_id DESC)")
    op.create_index("ix_events_entity", "events", ["entity_type", "entity_id"])
    op.create_index("ix_events_actor", "events", ["actor_id"])
    op.create_index("ix_events_action", "events", ["action"])
    op.create_index("ix_events_spaces", "events", ["space_ids"], postgresql_using="gin")
    op.execute("""CREATE FUNCTION audit_reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Audit rows are immutable' USING ERRCODE = '55000'; END; $$""")
    op.execute("CREATE TRIGGER events_immutable BEFORE UPDATE OR DELETE ON events "
               "FOR EACH ROW EXECUTE FUNCTION audit_reject_mutation()")
    op.execute("CREATE TRIGGER events_no_truncate BEFORE TRUNCATE ON events "
               "FOR EACH STATEMENT EXECUTE FUNCTION audit_reject_mutation()")
    op.execute("""DO $$ DECLARE first_day timestamptz; last_day timestamptz; part text;
        BEGIN FOR i IN -1..2 LOOP
            first_day := date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
                         + make_interval(months => i);
            last_day := first_day + interval '1 month';
            part := 'events_' || to_char(first_day AT TIME ZONE 'UTC', 'YYYYMM');
            EXECUTE format('CREATE TABLE %I PARTITION OF events FOR VALUES FROM (%L) TO (%L)',
                           part, first_day, last_day);
        END LOOP; END; $$""")
    op.create_table("export_jobs", sa.Column("id", sa.String(), primary_key=True),
        sa.Column("status", sa.String(), nullable=False), sa.Column("file_key", sa.String(), nullable=False),
        sa.Column("rows", sa.Integer()), sa.Column("filters", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True)))


def downgrade():
    # Destructive retention is an explicit operator action, never an application API.
    op.drop_table("export_jobs")
    op.drop_table("events")
    op.execute("DROP FUNCTION audit_reject_mutation()")
    op.drop_table("consumed_events")
