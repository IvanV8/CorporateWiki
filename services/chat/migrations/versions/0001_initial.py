"""Chat-owned database; no foreign-service tables or ORM imports."""
from alembic import op

revision = "chat_0001"
down_revision = None
branch_labels = None
depends_on = None

TABLES = [
    """CREATE TABLE sessions (id varchar PRIMARY KEY, user_id varchar NOT NULL,
        title varchar(200) NOT NULL DEFAULT '', space_ids varchar[] NOT NULL DEFAULT '{}',
        attached_document_id varchar, created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL)""",
    """CREATE TABLE messages (id varchar PRIMARY KEY,
        session_id varchar NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        role varchar NOT NULL CHECK (role IN ('user','assistant')), content text NOT NULL DEFAULT '',
        finish_reason varchar CHECK (finish_reason IN ('stop','length','no_answer','error')),
        model varchar, prompt_tokens integer NOT NULL DEFAULT 0, completion_tokens integer NOT NULL DEFAULT 0,
        latency_ms integer NOT NULL DEFAULT 0, ttft_ms integer, degraded boolean NOT NULL DEFAULT false,
        space_ids varchar[] NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL)""",
    """CREATE TABLE citations (message_id varchar REFERENCES messages(id) ON DELETE CASCADE,
        idx integer CHECK (idx >= 1), chunk_id varchar NOT NULL, document_id varchar NOT NULL,
        space_id varchar NOT NULL, version_id varchar, heading_path text NOT NULL DEFAULT '',
        anchor varchar NOT NULL, page_from integer, page_to integer, score_rerank double precision,
        rank integer NOT NULL, payload jsonb NOT NULL, deleted boolean NOT NULL DEFAULT false,
        PRIMARY KEY (message_id, idx))""",
    """CREATE TABLE feedback (message_id varchar REFERENCES messages(id) ON DELETE CASCADE,
        user_id varchar NOT NULL, rating varchar NOT NULL CHECK (rating IN ('up','down')),
        comment text, citation_ids jsonb NOT NULL DEFAULT '[]', created_at timestamptz NOT NULL,
        PRIMARY KEY(message_id,user_id))""",
    """CREATE TABLE outbox (id varchar PRIMARY KEY, event jsonb NOT NULL,
        created_at timestamptz NOT NULL, published_at timestamptz,
        attempts integer NOT NULL DEFAULT 0, next_attempt_at timestamptz NOT NULL)""",
    "CREATE TABLE consumed_events (event_id varchar PRIMARY KEY, consumed_at timestamptz NOT NULL)",
    "CREATE TABLE deleted_documents (document_id varchar PRIMARY KEY)",
    """CREATE TABLE dead_letters (id varchar PRIMARY KEY, event jsonb NOT NULL,
        error text NOT NULL, created_at timestamptz NOT NULL)""",
    """CREATE TABLE idempotency_keys (scope varchar NOT NULL, key varchar NOT NULL,
        request_hash varchar(64) NOT NULL, response jsonb NOT NULL, created_at timestamptz NOT NULL,
        PRIMARY KEY(scope,key))""",
]


def upgrade():
    for statement in TABLES:
        op.execute(statement)
    for statement in [
        "CREATE INDEX ix_sessions_user_updated ON sessions(user_id, updated_at DESC)",
        "CREATE INDEX ix_messages_session_created ON messages(session_id,created_at)",
        "CREATE INDEX ix_citations_document_id ON citations(document_id)",
        "CREATE INDEX ix_outbox_pending ON outbox(next_attempt_at) WHERE published_at IS NULL",
    ]:
        op.execute(statement)


def downgrade():
    for table in ["idempotency_keys", "dead_letters", "deleted_documents", "consumed_events",
                  "outbox", "feedback", "citations", "messages", "sessions"]:
        op.execute(f"DROP TABLE {table}")
