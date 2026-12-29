"""注册的公共等待与确认后继续（CF-WO-004）：foundation_runs 增加 continuation。

确认的候选如需后续步骤，领域在候选时声明继续处理器标识与可序列化输入；
`continuation`（JSON，含 handler/version/input）与候选在同一事务冻结，确认
成功后驱动已注册的继续处理器。既有库用 `ADD COLUMN IF NOT EXISTS` 补列
（存量运行为 NULL＝无继续步骤，保持原语义），新建库由 p0001 的 create_all
带上该列后本步成为空操作，两条路径结果一致。不改动既有列、约束或数据。

Revision ID: p0003
Revises: p0002
Create Date: 2026-12-12
"""

from alembic import op

revision = "p0003"
down_revision = "p0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE foundation_runs ADD COLUMN IF NOT EXISTS continuation JSON")


def downgrade() -> None:
    op.execute("ALTER TABLE foundation_runs DROP COLUMN IF EXISTS continuation")
