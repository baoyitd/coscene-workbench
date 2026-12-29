"""候选修订链、人工决定时间及内部审计时间（加法升级）。

Revision ID: p0005
Revises: p0004
"""
from alembic import op

revision = "p0005"
down_revision = "p0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE foundation_actions ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ")
    op.execute("ALTER TABLE foundation_actions ADD COLUMN IF NOT EXISTS amended_from VARCHAR(40)")
    op.execute("ALTER TABLE foundation_actions ADD COLUMN IF NOT EXISTS amended_to VARCHAR(40)")
    op.execute("ALTER TABLE foundation_audit ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now()")


def downgrade() -> None:
    op.execute("ALTER TABLE foundation_audit DROP COLUMN IF EXISTS created_at")
    op.execute("ALTER TABLE foundation_actions DROP COLUMN IF EXISTS amended_to")
    op.execute("ALTER TABLE foundation_actions DROP COLUMN IF EXISTS amended_from")
    op.execute("ALTER TABLE foundation_actions DROP COLUMN IF EXISTS decided_at")
