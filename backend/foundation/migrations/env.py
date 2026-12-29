"""公共表迁移环境（Alembic）。

底座公共表（身份、实例绑定、会话、消息、运行、动作、留痕）的版本化迁移入口。
初始版本直接按当前公共 ORM 元数据建表；后续切片在此目录追加版本脚本。
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool

config = context.config
VERSION_TABLE = config.get_main_option("version_table", "cf_foundation_alembic_version")

from foundation.actions import ActionBase  # noqa: E402
from foundation.data import Base  # noqa: E402

METADATAS = (Base.metadata, ActionBase.metadata)


def _configure(connection):
    context.configure(connection=connection, version_table=VERSION_TABLE,
                      target_metadata=Base.metadata, include_schemas=False)


if context.is_offline_mode():
    raise RuntimeError("公共迁移只支持在线模式")
connectable = create_engine(config.get_main_option("sqlalchemy.url"), poolclass=pool.NullPool)
with connectable.connect() as connection:
    _configure(connection)
    with context.begin_transaction():
        context.run_migrations()
