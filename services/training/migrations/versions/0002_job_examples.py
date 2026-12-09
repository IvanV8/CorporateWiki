"""Persist job example snapshots and allow zero examples reported by a worker."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "training_0002"
down_revision = "training_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "jobs", sa.Column("examples", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))
    )
    op.drop_constraint("job_examples_used", "jobs", type_="check")
    op.create_check_constraint("job_examples_used", "jobs", "examples_used >= 0")


def downgrade():
    op.drop_constraint("job_examples_used", "jobs", type_="check")
    op.create_check_constraint("job_examples_used", "jobs", "examples_used > 0")
    op.drop_column("jobs", "examples")
