"""资料样例上下文字段：对既有行可空，保留原始数据。"""
from alembic import op

revision = "r0003"
down_revision = "r0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE review_lab_documents ADD COLUMN IF NOT EXISTS category VARCHAR(40)")
    op.execute("ALTER TABLE review_lab_documents ADD COLUMN IF NOT EXISTS source_context VARCHAR(80)")


def downgrade() -> None:
    op.execute("ALTER TABLE review_lab_documents DROP COLUMN IF EXISTS source_context")
    op.execute("ALTER TABLE review_lab_documents DROP COLUMN IF EXISTS category")
