"""Initial access schema. Alembic's version table makes repeat upgrades no-ops."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_access"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("users",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("email", sa.String(), nullable=False, unique=True),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table("spaces",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("slug", sa.String(), nullable=False, unique=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("acl_policy", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("acl_policy IN ('space_members', 'all_employees', 'explicit')"))
    op.create_table("user_roles",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("space_id", sa.String(), sa.ForeignKey("spaces.id", ondelete="CASCADE")),
        sa.CheckConstraint("role IN ('admin', 'editor', 'viewer')"),
        sa.CheckConstraint("role != 'admin' OR space_id IS NULL"),
        sa.UniqueConstraint("user_id", "role", "space_id"))
    op.create_index("ix_user_roles_user_id", "user_roles", ["user_id"])
    op.create_index("uq_user_roles_global", "user_roles", ["user_id", "role"], unique=True,
                    postgresql_where=sa.text("space_id IS NULL"))
    op.create_table("space_members",
        sa.Column("space_id", sa.String(), sa.ForeignKey("spaces.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("role IN ('admin', 'editor', 'viewer')"))
    op.create_index("ix_space_members_user_id", "space_members", ["user_id"])
    op.create_table("signing_keys",
        sa.Column("kid", sa.String(), primary_key=True),
        sa.Column("alg", sa.String(), nullable=False, server_default="EdDSA"),
        sa.Column("public_pem", sa.Text(), nullable=False),
        sa.Column("private_pem", sa.Text()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table("policy_state",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default="1"),
        sa.CheckConstraint("id = 1"))
    op.execute("INSERT INTO policy_state (id, version) VALUES (1, 1)")
    op.create_table("outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_index("ix_outbox_pending", "outbox", ["published_at"],
                    postgresql_where=sa.text("published_at IS NULL"))
    op.create_table("consumed_events",
        sa.Column("event_id", sa.String(), primary_key=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table("dead_letters",
        sa.Column("event_id", sa.String(), primary_key=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table("idempotency_records",
        sa.Column("subject", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("response", postgresql.JSONB()))


def downgrade():
    for name in ("idempotency_records", "dead_letters", "consumed_events", "outbox", "policy_state",
                 "signing_keys", "space_members", "user_roles", "spaces", "users"):
        op.drop_table(name)
