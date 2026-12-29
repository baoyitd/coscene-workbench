"""外部调用记录（CF-WO-005）：foundation_external_calls 表。

本地调用身份、原运行/用户/页面/对象、效果、请求摘要与哈希在提交前持久化；
可靠取得的远端任务编号随状态流转保存；重放/查询不重复提交。既有库用
`CREATE TABLE IF NOT EXISTS` 补表（不改动既有表、约束或数据），新建库由
p0001 的 create_all 带上该表后本步成为空操作，两条路径结果一致。

Revision ID: p0004
Revises: p0003
Create Date: 2026-12-13
"""

from alembic import op

from foundation.external import ExternalCall

revision = "p0004"
down_revision = "p0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ExternalCall.__table__.create(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    ExternalCall.__table__.drop(bind=op.get_bind(), checkfirst=True)
