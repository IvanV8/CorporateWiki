"""Create registry model versions, deployment history, and outbox."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "registry_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "model_versions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("alias", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("base_model", sa.String(200), nullable=False),
        sa.Column("version", sa.Numeric(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("artifact_uri", sa.String(500)),
        sa.Column("dataset_id", sa.String()),
        sa.Column("evaluation_id", sa.String()),
        sa.Column("metrics", JSONB, nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deployed_at", sa.DateTime(timezone=True)),
        sa.Column("retired_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("kind IN ('base', 'adapter')", name="ck_model_versions_kind"),
        sa.CheckConstraint(
            "status IN ('registered', 'evaluated', 'deployed', 'retired')", name="ck_model_versions_status"
        ),
        sa.CheckConstraint("version >= 1 AND version = trunc(version)", name="ck_model_versions_version"),
        sa.UniqueConstraint("alias", "version", name="uq_model_versions_alias_version"),
    )
    op.create_index(
        "uq_model_versions_active_alias",
        "model_versions",
        ["alias"],
        unique=True,
        postgresql_where=sa.text("status = 'deployed'"),
    )
    op.create_index("ix_model_versions_created", "model_versions", ["created_at", "id"])
    op.create_table(
        "deployments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("alias", sa.String(100), nullable=False),
        sa.Column("model_version_id", sa.String(), sa.ForeignKey("model_versions.id"), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("previous_version_id", sa.String(), sa.ForeignKey("model_versions.id")),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("note", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('deploy', 'rollback')", name="ck_deployments_action"),
    )
    op.create_index("ix_deployments_created", "deployments", ["created_at", "id"])
    op.create_index("ix_deployments_alias_created", "deployments", ["alias", "created_at", "id"])
    op.create_table(
        "idempotency_keys",
        sa.Column("operation", sa.String(), primary_key=True),
        sa.Column("owner_id", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response", JSONB, nullable=False),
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
        "ix_outbox_pending",
        "outbox",
        ["next_attempt_at"],
        postgresql_where=sa.text("published_at IS NULL AND attempts < 5"),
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
    op.drop_table("deployments")
    op.drop_table("model_versions")
