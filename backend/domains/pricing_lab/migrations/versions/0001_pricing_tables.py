"""渠道报价领域初始业务表。

Revision ID: g0001
Revises:
Create Date: 2026-12-04
"""

import sys
from pathlib import Path

from alembic import op

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

revision = "g0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    from domains.pricing_lab.backend import Base
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    from domains.pricing_lab.backend import Base
    Base.metadata.drop_all(bind=op.get_bind())
