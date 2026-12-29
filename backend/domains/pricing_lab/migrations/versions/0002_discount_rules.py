"""渠道报价领域：折扣上限规则表（CF-WO-007 受限写辅助的最小业务表）。

Revision ID: g0002
Revises: g0001
Create Date: 2026-12-16

对既有库为追加式 `create_all`（已有表不受影响，新表为空）；新建库由
g0001 的 create_all 直接带上该表后本步成为空操作，两条路径结果一致。
既有报价、会话、待确认动作、外部事项与公共数据不受影响。
"""

import sys
from pathlib import Path

from alembic import op

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

revision = "g0002"
down_revision = "g0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from domains.pricing_lab.backend import Base
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    from domains.pricing_lab.backend import DiscountRule
    DiscountRule.__table__.drop(bind=op.get_bind())
