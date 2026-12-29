"""公共核心初始表：身份、实例绑定、会话、消息、运行、人工动作、审计留痕。

创建表与约束；不写入业务数据（合成样例数据由领域 seed 与维护工具负责）。

Revision ID: p0001
Revises:
Create Date: 2026-12-04
"""

from alembic import op

from foundation.actions import ActionBase
from foundation.data import Base

revision = "p0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    for metadata in (Base.metadata, ActionBase.metadata):
        metadata.create_all(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    for metadata in (ActionBase.metadata, Base.metadata):
        metadata.drop_all(bind=bind)
