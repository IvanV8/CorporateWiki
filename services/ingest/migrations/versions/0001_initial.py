"""Initial ingest schema, immutable revision."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '0001_ingest'
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('jobs',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('document_id', sa.String(), nullable=False),
        sa.Column('version_id', sa.String(), nullable=False),
        sa.Column('space_id', sa.String(), nullable=False),
        sa.Column('mode', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('priority', sa.Integer(), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('namespace', sa.String(), nullable=False),
        sa.Column('progress', sa.Integer(), nullable=False),
        sa.Column('chunks_total', sa.Integer(), nullable=False),
        sa.Column('chunks_reused', sa.Integer(), nullable=False),
        sa.Column('error', JSONB()), sa.Column('payload', JSONB(), nullable=False),
        sa.Column('checkpoint', JSONB(), nullable=False), sa.Column('source', sa.LargeBinary()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True)),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.Column('cancelled_at', sa.DateTime(timezone=True)),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('progress_at', sa.DateTime(timezone=True)),
        sa.Column('emitted_progress', sa.Integer(), nullable=False))
    op.create_index('ix_jobs_queue', 'jobs', ['status', 'priority', 'created_at'])
    op.create_index('ix_jobs_document', 'jobs', ['document_id'])
    op.create_table('job_stages',
        sa.Column('job_id', sa.String(), sa.ForeignKey('jobs.id'), primary_key=True),
        sa.Column('name', sa.String(), primary_key=True),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True)),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.Column('items_total', sa.Integer(), nullable=False),
        sa.Column('items_done', sa.Integer(), nullable=False), sa.Column('error', sa.String()))
    op.create_table('outbox', sa.Column('id', sa.String(), primary_key=True),
        sa.Column('event', JSONB(), nullable=False), sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True)))
    op.create_table('consumed_events', sa.Column('event_id', sa.String(), primary_key=True),
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=False))
    op.create_table('dlq', sa.Column('id', sa.String(), primary_key=True), sa.Column('job_id', sa.String()),
        sa.Column('event', JSONB(), nullable=False), sa.Column('error', sa.String(), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False), sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))
    op.create_table('idempotency', sa.Column('key', sa.String(), primary_key=True),
        sa.Column('fingerprint', sa.String(), nullable=False), sa.Column('response', JSONB(), nullable=False))
    op.create_table('deleted_documents', sa.Column('id', sa.String(), primary_key=True))

def downgrade():
    for table in ('deleted_documents', 'idempotency', 'dlq', 'consumed_events', 'outbox', 'job_stages', 'jobs'):
        op.drop_table(table)
