"""Database-enforced immutability of saved versions.

Revisions and their parent links can never be updated or deleted (only `branch_id` may be filled
in once, from NULL, for a draft's very first revision). Even a bug in the application cannot
rewrite history. TRUNCATE (used by the reset command) is a statement-level operation and is not
blocked.

Revision ID: 0002_immutable
Revises: 0001_initial
"""
from alembic import op

revision = "0002_immutable"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE OR REPLACE FUNCTION lex_revisions_immutable() RETURNS trigger AS $$
    BEGIN
      IF TG_OP = 'UPDATE'
         AND OLD.branch_id IS NULL AND NEW.branch_id IS NOT NULL
         AND NEW.id = OLD.id AND NEW.document_id = OLD.document_id AND NEW.seq = OLD.seq
         AND NEW.content::text = OLD.content::text AND NEW.content_hash = OLD.content_hash
         AND NEW.message = OLD.message AND NEW.kind = OLD.kind
         AND NEW.author_id IS NOT DISTINCT FROM OLD.author_id
         AND NEW.created_at = OLD.created_at THEN
        RETURN NEW;
      END IF;
      RAISE EXCEPTION 'saved versions are immutable (% on revisions blocked)', TG_OP;
    END $$ LANGUAGE plpgsql;
    """)
    op.execute("""
    CREATE TRIGGER revisions_immutable BEFORE UPDATE OR DELETE ON revisions
      FOR EACH ROW EXECUTE FUNCTION lex_revisions_immutable();
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION lex_revision_parents_immutable() RETURNS trigger AS $$
    BEGIN
      RAISE EXCEPTION 'revision history is immutable (% on revision_parents blocked)', TG_OP;
    END $$ LANGUAGE plpgsql;
    """)
    op.execute("""
    CREATE TRIGGER revision_parents_immutable BEFORE UPDATE OR DELETE ON revision_parents
      FOR EACH ROW EXECUTE FUNCTION lex_revision_parents_immutable();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS revision_parents_immutable ON revision_parents")
    op.execute("DROP TRIGGER IF EXISTS revisions_immutable ON revisions")
    op.execute("DROP FUNCTION IF EXISTS lex_revision_parents_immutable()")
    op.execute("DROP FUNCTION IF EXISTS lex_revisions_immutable()")
