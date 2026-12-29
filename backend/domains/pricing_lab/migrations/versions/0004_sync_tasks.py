"""调价任务领域台账（批准意图与已核验回执）。"""
from alembic import op

revision = "g0004"
down_revision = "g0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from domains.pricing_lab.backend import PriceSyncTask
    PriceSyncTask.__table__.create(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    from domains.pricing_lab.backend import PriceSyncTask
    PriceSyncTask.__table__.drop(bind=op.get_bind(), checkfirst=True)
