"""Documents database, independent of all other services."""
from alembic import op

revision = "documents_0001"
down_revision = None
branch_labels = None
depends_on = None

TABLES = [
    """CREATE TABLE spaces (id varchar PRIMARY KEY, slug varchar NOT NULL,
        title varchar NOT NULL, doc_count integer NOT NULL DEFAULT 0 CHECK (doc_count >= 0),
        deleted boolean NOT NULL DEFAULT false)""",
    """CREATE TABLE documents (
        id varchar PRIMARY KEY, space_id varchar NOT NULL REFERENCES spaces(id),
        slug varchar NOT NULL, title varchar(200) NOT NULL, doc_type varchar NOT NULL,
        status varchar NOT NULL DEFAULT 'pending', current_version_id varchar,
        tags varchar[] NOT NULL DEFAULT '{}', acl varchar[] NOT NULL DEFAULT '{}',
        language varchar NOT NULL DEFAULT 'ru', created_by varchar NOT NULL,
        created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL,
        published_at timestamptz, deleted_at timestamptz,
        processing jsonb NOT NULL DEFAULT '{}', chunk_count integer NOT NULL DEFAULT 0,
        UNIQUE(space_id, slug))""",
    """CREATE TABLE document_versions (
        id varchar PRIMARY KEY, document_id varchar NOT NULL REFERENCES documents(id),
        version_no integer NOT NULL CHECK (version_no >= 1), sha256 varchar(64) NOT NULL,
        mime varchar NOT NULL, size_bytes bigint NOT NULL, source_key varchar NOT NULL,
        original_name varchar NOT NULL, page_count integer, status varchar NOT NULL DEFAULT 'pending',
        is_current boolean NOT NULL DEFAULT false, change_summary text NOT NULL DEFAULT '',
        created_by varchar NOT NULL, created_at timestamptz NOT NULL,
        parsed_md text, toc jsonb NOT NULL DEFAULT '[]', anchors jsonb NOT NULL DEFAULT '[]',
        content_hash varchar(64), event_at timestamptz, UNIQUE(document_id, version_no))""",
    """CREATE TABLE uploads (id varchar PRIMARY KEY, key varchar UNIQUE NOT NULL,
        file_name varchar NOT NULL, mime varchar NOT NULL, size_bytes bigint NOT NULL,
        sha256 varchar(64), created_by varchar NOT NULL, expires_at timestamptz NOT NULL,
        consumed_at timestamptz)""",
    """CREATE TABLE doc_links (
        from_document_id varchar REFERENCES documents(id), to_document_id varchar REFERENCES documents(id),
        kind varchar NOT NULL, PRIMARY KEY(from_document_id, to_document_id, kind))""",
    """CREATE TABLE outbox (id varchar PRIMARY KEY, event jsonb NOT NULL,
        created_at timestamptz NOT NULL, published_at timestamptz,
        attempts integer NOT NULL DEFAULT 0, next_attempt_at timestamptz NOT NULL)""",
    """CREATE TABLE consumed_events (event_id varchar PRIMARY KEY, consumed_at timestamptz NOT NULL)""",
    """CREATE TABLE dead_letters (id varchar PRIMARY KEY, event jsonb NOT NULL,
        error text NOT NULL, created_at timestamptz NOT NULL)""",
    """CREATE TABLE idempotency_keys (scope varchar NOT NULL, key varchar NOT NULL,
        request_hash varchar(64) NOT NULL, response jsonb NOT NULL,
        created_at timestamptz NOT NULL, PRIMARY KEY(scope, key))""",
]


def upgrade():
    for statement in TABLES:
        op.execute(statement)
    for statement in [
        "CREATE INDEX ix_documents_space_status ON documents(space_id, status)",
        "CREATE INDEX ix_documents_updated ON documents(updated_at DESC)",
        "CREATE INDEX ix_documents_tags ON documents USING gin(tags)",
        "CREATE INDEX ix_documents_title ON documents USING gin(to_tsvector('russian', title))",
        "CREATE INDEX ix_versions_document_current ON document_versions(document_id, is_current)",
        "CREATE UNIQUE INDEX uq_versions_current ON document_versions(document_id) WHERE is_current",
        "CREATE INDEX ix_versions_sha256 ON document_versions(sha256)",
        "CREATE INDEX ix_outbox_pending ON outbox(next_attempt_at) WHERE published_at IS NULL",
        "CREATE INDEX ix_links_target ON doc_links(to_document_id)",
        """ALTER TABLE documents ADD CONSTRAINT fk_current_version
           FOREIGN KEY(current_version_id) REFERENCES document_versions(id) DEFERRABLE INITIALLY DEFERRED""",
    ]:
        op.execute(statement)


def downgrade():
    op.execute("ALTER TABLE documents DROP CONSTRAINT fk_current_version")
    for table in ["idempotency_keys", "dead_letters", "consumed_events", "outbox", "doc_links",
                  "uploads", "document_versions", "documents", "spaces"]:
        op.execute(f"DROP TABLE {table}")
