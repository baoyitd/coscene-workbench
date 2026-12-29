"""资料访问策略列（CF-WO-002 R1-01）：review_lab_documents 增加 visibility。

领域自己的业务表演进（领域迁移，领域负责）：`normal` 之外的状态表示领域
已限制该资料的访问（合成策略探针）。既有行取默认值 `normal`，行为不变；
新建库由 r0001 的 create_all 带上该列后本步成为空操作。

Revision ID: r0002
Revises: r0001
Create Date: 2026-12-11
"""

from alembic import op

revision = "r0002"
down_revision = "r0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE review_lab_documents "
        "ADD COLUMN IF NOT EXISTS visibility VARCHAR(16) NOT NULL DEFAULT 'normal'")


def downgrade() -> None:
    op.execute("ALTER TABLE review_lab_documents DROP COLUMN IF EXISTS visibility")
