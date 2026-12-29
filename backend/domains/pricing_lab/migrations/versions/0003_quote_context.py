"""报价样例上下文字段：对既有行可空，保留原始数据。"""
from alembic import op

revision = "g0003"
down_revision = "g0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE pricing_lab_quotes ADD COLUMN IF NOT EXISTS product_name VARCHAR(80)")
    op.execute("ALTER TABLE pricing_lab_quotes ADD COLUMN IF NOT EXISTS price_context VARCHAR(80)")


def downgrade() -> None:
    op.execute("ALTER TABLE pricing_lab_quotes DROP COLUMN IF EXISTS price_context")
    op.execute("ALTER TABLE pricing_lab_quotes DROP COLUMN IF EXISTS product_name")
