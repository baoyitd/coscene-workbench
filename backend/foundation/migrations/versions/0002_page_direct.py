"""页面直接运行（CF-WO-002）：foundation_runs 增加受理时间序 created_at。

页面找回（按原页面/对象查询本人运行）需要可排序的受理时间；既有库用
`ADD COLUMN IF NOT EXISTS` 补列（存量行取迁移时刻默认值），新建库由
p0001 的 create_all 带上该列后本步成为空操作，两条路径结果一致。
不改动既有列、约束或数据。

Revision ID: p0002
Revises: p0001
Create Date: 2026-12-10
"""

from alembic import op

revision = "p0002"
down_revision = "p0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE foundation_runs "
        "ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now()")


def downgrade() -> None:
    op.execute("ALTER TABLE foundation_runs DROP COLUMN IF EXISTS created_at")
