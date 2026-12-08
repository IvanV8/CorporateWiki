"""initial dataset schema

Revision ID: 0001
Revises:
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "datasets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("space_id", sa.String(), nullable=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.String(2000), nullable=False, server_default=""),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("examples_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("examples_pending", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("examples_approved", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('draft', 'ready', 'archived')", name="ck_datasets_status"),
        sa.CheckConstraint("version >= 1", name="ck_datasets_version"),
        sa.CheckConstraint(
            "examples_pending >= 0 AND examples_approved >= 0 "
            "AND examples_total >= examples_pending + examples_approved",
            name="ck_datasets_counts",
        ),
    )
    op.create_index("ix_datasets_space_page", "datasets", ["space_id", "created_at", "id"])

    op.create_table(
        "examples",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "dataset_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("question", sa.String(2000), nullable=False),
        sa.Column("reference_answer", sa.String(8000), nullable=False),
        sa.Column("bad_answer", sa.String(8000), nullable=True),
        sa.Column("source_document", sa.String(300), nullable=True),
        sa.Column("source_version", sa.String(50), nullable=True),
        sa.Column("source_url", sa.String(500), nullable=True),
        sa.Column("category", sa.String(100), nullable=True),
        sa.Column("department", sa.String(100), nullable=True),
        sa.Column("author", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("reviewed_by", sa.String(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('draft', 'pending', 'approved', 'rejected')", name="ck_examples_status"
        ),
        sa.CheckConstraint(
            "((status IN ('approved', 'rejected')) AND reviewed_by IS NOT NULL "
            "AND reviewed_at IS NOT NULL) OR ((status IN ('draft', 'pending')) "
            "AND reviewed_by IS NULL AND reviewed_at IS NULL)",
            name="ck_examples_review",
        ),
    )
    op.create_index("ix_examples_dataset_page", "examples", ["dataset_id", "created_at", "id"])
    op.create_index("ix_examples_dataset_status", "examples", ["dataset_id", "status"])

    op.create_table(
        "idempotency_keys",
        sa.Column("scope", sa.String(64), primary_key=True),
        sa.Column("key", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "outbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.create_index(
        "ix_outbox_pending",
        "outbox",
        ["available_at", "created_at"],
        postgresql_where=sa.text("published_at IS NULL"),
    )

    op.create_table(
        "outbox_dlq",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("outbox_dlq")
    op.drop_index("ix_outbox_pending", table_name="outbox")
    op.drop_table("outbox")
    op.drop_table("idempotency_keys")
    op.drop_index("ix_examples_dataset_status", table_name="examples")
    op.drop_index("ix_examples_dataset_page", table_name="examples")
    op.drop_table("examples")
    op.drop_index("ix_datasets_space_page", table_name="datasets")
    op.drop_table("datasets")
