"""Create the evaluation queue, results, and outbox."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "evaluation_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "runs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("dataset_id", sa.String(), nullable=False),
        sa.Column("dataset_version", sa.BigInteger(), nullable=False),
        sa.Column("baseline_model", sa.String(), nullable=False),
        sa.Column("candidate_model", sa.String(), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("examples", JSONB, nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("progress", JSONB, nullable=False),
        sa.Column("metrics", JSONB, nullable=False),
        sa.Column("mock", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("next_case_at", sa.DateTime(timezone=True)),
        sa.Column("trace_id", sa.String(), nullable=False),
        sa.Column("traceparent", sa.String()),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')", name="run_status"
        ),
        sa.CheckConstraint("dataset_version >= 1", name="run_dataset_version"),
    )
    op.create_index("ix_runs_owner_created", "runs", ["created_by", "created_at", "id"])
    op.create_index(
        "ix_runs_pending",
        "runs",
        ["status", "created_at", "id"],
        postgresql_where=sa.text("status IN ('running', 'queued')"),
    )
    op.create_table(
        "result_cases",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("run_id", sa.String(), sa.ForeignKey("runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("expected", sa.Text(), nullable=False),
        sa.Column("baseline_answer", sa.Text(), nullable=False),
        sa.Column("candidate_answer", sa.Text(), nullable=False),
        sa.Column("verdict", sa.String(), nullable=False),
        sa.Column("baseline_ok", sa.Boolean(), nullable=False),
        sa.Column("candidate_ok", sa.Boolean(), nullable=False),
        sa.Column("source_document", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("position >= 1", name="case_position"),
        sa.CheckConstraint("verdict IN ('ok', 'wrong', 'missing_source')", name="case_verdict"),
        sa.UniqueConstraint("run_id", "position", name="uq_result_cases_run_position"),
    )
    op.create_table(
        "idempotency_keys",
        sa.Column("owner_id", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("run_id", sa.String(), sa.ForeignKey("runs.id", ondelete="CASCADE"), unique=True,
                  nullable=False),
    )
    op.create_table(
        "outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("event", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_outbox_pending", "outbox", ["next_attempt_at"], postgresql_where=sa.text("published_at IS NULL")
    )
    op.create_table(
        "dead_letters",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("event", JSONB, nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("dead_letters")
    op.drop_table("outbox")
    op.drop_table("idempotency_keys")
    op.drop_table("result_cases")
    op.drop_table("runs")
