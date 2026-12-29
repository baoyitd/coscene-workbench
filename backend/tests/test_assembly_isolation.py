"""W01 装配与隔离（需真实数据库的部分）：实例与逻辑库绑定、错绑拒绝启动。"""

from __future__ import annotations

import pytest
from conftest import INSTANCES, USERS, dsn, login
from foundation.contracts import InstanceConfig
from foundation.instance import create_instance_app


async def test_instances_bind_own_database(pair):
    """两实例使用同一套公共代码但各自独立的逻辑库。"""
    for client, (instance, _root) in zip(pair["clients"], pair["instances"], strict=True):
        await login(client, "alice")
        health = (await client.get("/api/health")).json()
        assert health["instance"] == instance.id
        catalog = (await client.get("/api/catalog")).json()
        assert catalog["instance_id"] == instance.id


async def test_refuse_start_when_database_bound_to_other_instance(instances, db_names):
    """把实例 A 指向已绑定实例 B 的数据库时拒绝启动。"""
    name = db_names()
    first_cfg, first_root = INSTANCES[0]
    app = create_instance_app(first_cfg, first_root, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        pass
    # 合成占位绑定仅供装配；错绑校验先拒绝启动，绝不连接该地址。
    second_cfg = InstanceConfig(id="pricing-lab", package="backend/domains/pricing_lab", port=0, external_services={"dealer_sync": "http://127.0.0.1:1"})
    second_root = INSTANCES[1][1]
    conflict = create_instance_app(second_cfg, second_root, dsn(name), synthetic_users=USERS)
    with pytest.raises(RuntimeError, match="绑定到其他实例"):
        async with conflict.router.lifespan_context(conflict):
            pass


async def test_refuse_start_when_package_version_mismatch(instances, db_names):
    """库内已登记的领域包版本与当前不一致时拒绝启动（本切片未实现升级迁移）。"""
    import json
    from pathlib import Path
    import shutil
    import tempfile

    name = db_names()
    first_cfg, first_root = INSTANCES[0]
    app = create_instance_app(first_cfg, first_root, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        pass
    with tempfile.TemporaryDirectory() as tmp:
        copied = Path(tmp) / "review_lab"
        shutil.copytree(first_root, copied)
        manifest = json.loads((copied / "manifest.json").read_text())
        manifest["version"] = "9.9.9"
        (copied / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False))
        mismatch = create_instance_app(first_cfg, copied, dsn(name), synthetic_users=USERS)
        with pytest.raises(RuntimeError, match="版本与库内登记不一致"):
            async with mismatch.router.lifespan_context(mismatch):
                pass
