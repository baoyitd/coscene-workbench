"""资料审阅领域（review_lab）迁移环境：领域业务表由领域自己版本化管理。"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool

config = context.config
PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

connectable = create_engine(config.get_main_option("sqlalchemy.url"), poolclass=pool.NullPool)
with connectable.connect() as connection:
    context.configure(connection=connection,
                      version_table=config.get_main_option("version_table"),
                      target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()
