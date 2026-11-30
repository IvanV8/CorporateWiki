"""Retrieval index, authorization projection, cache revision and event deduplication."""

from alembic import op

revision = "0001_retrieval"
down_revision = None
branch_labels = None
depends_on = None

DDL = [
    "CREATE EXTENSION IF NOT EXISTS vector",
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    """CREATE TABLE index_state (
        id integer PRIMARY KEY CHECK (id = 1), revision bigint NOT NULL DEFAULT 0
    )""",
    "INSERT INTO index_state(id) VALUES (1)",
    """CREATE TABLE namespaces (
        id text PRIMARY KEY, name text NOT NULL UNIQUE, space_id text NOT NULL,
        status text NOT NULL CHECK (status IN ('building','active','retired')),
        created_at timestamptz NOT NULL DEFAULT now(), retire_at timestamptz
    )""",
    """CREATE TABLE aliases (
        alias text PRIMARY KEY,
        namespace_id text NOT NULL REFERENCES namespaces(id) ON DELETE RESTRICT,
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE document_metadata (
        document_id text PRIMARY KEY, space_id text, acl text[], doc_type text, language text,
        updated_at timestamptz NOT NULL DEFAULT now(), event_at timestamptz,
        is_deleted boolean NOT NULL DEFAULT false
    )""",
    """CREATE TABLE chunks (
        id text PRIMARY KEY,
        namespace_id text NOT NULL REFERENCES namespaces(id) ON DELETE CASCADE,
        document_id text NOT NULL, version_id text NOT NULL, space_id text NOT NULL,
        acl text[] NOT NULL DEFAULT '{}', ordinal integer NOT NULL CHECK (ordinal >= 0),
        heading_path text NOT NULL, text text NOT NULL, token_count integer,
        anchor text NOT NULL, page_from integer, page_to integer, char_start integer,
        char_end integer, content_hash text NOT NULL, is_deleted boolean NOT NULL DEFAULT false,
        updated_at timestamptz NOT NULL DEFAULT now(),
        tsv tsvector GENERATED ALWAYS AS (to_tsvector('russian'::regconfig, text)) STORED
    )""",
    # Unconstrained storage accepts every dimension allowed by ChunkInput.
    # The common 1024-dimensional model has an indexed expression; other dimensions use exact search.
    """CREATE TABLE embeddings (
        chunk_id text PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
        model text NOT NULL, dim integer NOT NULL CHECK (dim BETWEEN 256 AND 4096),
        vector vector NOT NULL, CHECK (vector_dims(vector) = dim)
    )""",
    """CREATE INDEX embeddings_hnsw_1024 ON embeddings USING hnsw
        ((vector::vector(1024)) vector_cosine_ops)
        WITH (m=16, ef_construction=64) WHERE dim = 1024""",
    "CREATE INDEX chunks_tsv ON chunks USING gin(tsv)",
    "CREATE INDEX chunks_trgm ON chunks USING gin(text gin_trgm_ops)",
    "CREATE INDEX chunks_namespace_document ON chunks(namespace_id, document_id)",
    "CREATE INDEX chunks_neighbors ON chunks(namespace_id, document_id, version_id, ordinal)",
    "CREATE INDEX chunks_acl ON chunks USING gin(acl)",
    "CREATE INDEX chunks_spaces ON chunks(space_id)",
    "CREATE INDEX namespaces_retire ON namespaces(retire_at) WHERE status = 'retired'",
    """CREATE TABLE consumed_events (
        event_id text PRIMARY KEY, consumed_at timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE dead_letters (
        id text PRIMARY KEY, event jsonb NOT NULL, error text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE idempotency (
        key text PRIMARY KEY, fingerprint text NOT NULL, response jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
]


def upgrade():
    for statement in DDL:
        op.execute(statement)


def downgrade():
    for table in (
        "idempotency", "dead_letters", "consumed_events", "embeddings", "chunks",
        "document_metadata", "aliases", "namespaces", "index_state",
    ):
        op.execute(f"DROP TABLE {table}")
