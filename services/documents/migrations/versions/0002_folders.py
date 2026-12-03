"""B2 folder hierarchy and document ownership metadata."""
from alembic import op

revision = "documents_0002"
down_revision = "documents_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE IF NOT EXISTS folders (
        id varchar PRIMARY KEY, space_id varchar NOT NULL REFERENCES spaces(id),
        name varchar(100) NOT NULL, parent_id varchar REFERENCES folders(id),
        created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL,
        CONSTRAINT uq_folders_name UNIQUE NULLS NOT DISTINCT (space_id, parent_id, name))""")
    op.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS department varchar(100) NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS owner jsonb")
    op.execute("""ALTER TABLE documents ADD COLUMN IF NOT EXISTS folder_id varchar
        REFERENCES folders(id) ON DELETE SET NULL""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_documents_folder ON documents(folder_id)")


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_documents_folder")
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS folder_id")
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS owner")
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS department")
    op.execute("DROP TABLE IF EXISTS folders")
