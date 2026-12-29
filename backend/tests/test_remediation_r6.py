"""第六轮整改回归（R6-01 至 R6-03，按修订范围）：无归属残留不自动认领、
bootstrap 复用不改写服务身份、guard 连接核验一致。

范围修订：中断残留自动恢复与复杂自动清理不作为本轮门槛；来源不明资源
保留并提示人工核对。负向删库只调用保护逻辑，危险容器路径用伪命令。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from conftest import ADMIN_DSN, INSTANCES, USERS, dsn, sync_dsn

PRODUCT = Path(__file__).resolve().parents[2]


def plain_dsn(name: str) -> str:
    # CF-WO-003：由 conftest 的服务基址派生（支持 CF_DB_ADMIN_URL 重定向）。
    # 本文件中 bootstrap 伪环境的 CF_DB_ADMIN_URL 固定值是不连库的夹具输入，保持不变。
    return sync_dsn(name)


async def _boot(cfg, root, name):
    from foundation.instance import create_instance_app
    app = create_instance_app(cfg, root, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        pass


def _load_db_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location("cf_r6_db_tool_test", PRODUCT / "tools/db.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _guard_env(tmp_path, entries: dict):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"databases": entries, "processes": {}, "containers": {}}))
    os.environ["CF_LEDGER_FILE"] = str(ledger)


def _full_entry(tool, admin, name, instance="review-lab"):
    oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()[0]
    return {"instance": instance, "admin": tool.admin_locator(), "oid": oid,
            "system_id": tool.system_identifier(admin)}


# --------------------------------------------------------------- R6-01 无归属不自动认领

async def test_missing_column_residue_not_adopted(instances, db_names):
    """完整表名 + 空数据但缺列（foundation_runs.prompt 被删）：服务与 CLI 均
    零写入拒绝，不得自动恢复或认领（R6-01 反例一）。"""
    from foundation.migrator import run_migrations
    (_cfg, review_root), _ = instances
    name = db_names()
    run_migrations(dsn(name), PRODUCT / "backend/foundation/migrations",
                   "cf_foundation_alembic_version")
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("ALTER TABLE foundation_runs DROP COLUMN prompt")
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(_cfg, review_root, name)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
           "CF_DB_URL_PRICING_LAB": dsn(name)}
    proc = subprocess.run([sys.executable, "tools/db.py", "--instance", "pricing-lab",
                           "migrate"], cwd=PRODUCT, env=env, capture_output=True, text=True)
    assert proc.returncode != 0
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0
        columns = {row[0] for row in conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='foundation_runs'").fetchall()}
        assert "prompt" not in columns  # 原状保留：缺失的列未被悄悄恢复
        assert conn.execute("SELECT to_regclass('public.pricing_lab_quotes')"
                            ).fetchone()[0] is None  # 未写入领域表


async def test_complete_empty_structure_without_provenance_not_adopted(instances, db_names):
    """完整空公共结构但无任何实例/包/契约来源证明：服务启动不得认领（R6-01 反例二）。"""
    from foundation.migrator import run_migrations
    (_cfg, review_root), _ = instances
    name = db_names()
    run_migrations(dsn(name), PRODUCT / "backend/foundation/migrations",
                   "cf_foundation_alembic_version")
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0
        assert conn.execute("SELECT to_regclass('public.foundation_runs')"
                            ).fetchone()[0] is not None


# --------------------------------------------------------------- R6-02 复用不改写服务身份

def _bootstrap_root(tmp_path, ledger_data: dict):
    root = tmp_path
    for path in ("tools", "backend", "frontend", "fakebin", "run"):
        (root / path).mkdir(parents=True, exist_ok=True)
    shutil.copy2(PRODUCT / "tools/bootstrap.sh", root / "tools/bootstrap.sh")
    shutil.copy2(PRODUCT / "tools/ledger.py", root / "tools/ledger.py")
    (root / "frontend/package-lock.json").write_text("{}")
    (root / "run/ledger.json").write_text(json.dumps(ledger_data))
    for name in ("uv", "npm"):
        stub = root / "fakebin" / name
        stub.write_text("#!/bin/sh\nexit 0\n")
        stub.chmod(0o755)
    return root


def test_bootstrap_reuse_does_not_rewrite_service_identity(tmp_path):
    """复用路径：账本登记的服务身份（容器 B）不被当前 ADMIN_URL（服务 A）改写。"""
    root = _bootstrap_root(tmp_path, {
        "databases": {}, "processes": {},
        "containers": {"cf-product-db": {"image": "postgres:16-alpine",
                                         "container_id": "synthetic-b-id",
                                         "admin": "127.0.0.1:64689",
                                         "system_id": "synthetic-b-system",
                                         "created": "old"}}})
    docker = root / "fakebin/docker"
    docker.write_text("""#!/bin/bash
case "$1" in
  ps) echo cf-product-db ;;
  inspect) echo product-tools ;;
  start) exit 0 ;;
  exec) exit 0 ;;
esac
exit 0
""")
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{root / 'fakebin'}:/usr/bin:/bin",
           "CF_LEDGER_FILE": str(root / "run/ledger.json"),
           "CF_DB_ADMIN_URL": "postgresql://cf_product:cf_product_local@127.0.0.1:55441/postgres"}
    process = subprocess.run(["/bin/bash", "tools/bootstrap.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=30)
    entry = json.loads((root / "run/ledger.json").read_text())["containers"]["cf-product-db"]
    assert process.returncode == 0, process.stdout + process.stderr
    assert entry["admin"] == "127.0.0.1:64689" and entry["system_id"] == "synthetic-b-system"


def test_bootstrap_creation_records_service_identity(tmp_path):
    """创建路径（正向）：新容器创建时记录实际服务定位与标识（供 teardown 核验）。"""
    root = _bootstrap_root(tmp_path, {"databases": {}, "processes": {}, "containers": {}})
    docker = root / "fakebin/docker"
    docker.write_text("""#!/bin/bash
case "$1 $2" in
  "ps -a") exit 0 ;;                       # 无同名容器 → 走创建分支
  "run -d") exit 0 ;;
  "inspect -f") echo synthetic-new-id ;;
  "exec cf-product-db")
    if [[ "$*" == *system_identifier* ]]; then echo synthetic-sysid-123; fi
    exit 0 ;;
esac
exit 0
""")
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{root / 'fakebin'}:/usr/bin:/bin",
           "CF_LEDGER_FILE": str(root / "run/ledger.json")}
    process = subprocess.run(["/bin/bash", "tools/bootstrap.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=30)
    entry = json.loads((root / "run/ledger.json").read_text())["containers"]["cf-product-db"]
    assert process.returncode == 0, process.stdout + process.stderr
    assert entry["container_id"] == "synthetic-new-id"
    assert entry["system_id"] == "synthetic-sysid-123"


# --------------------------------------------------------------- R6-03 guard 一致核验

def test_drop_guard_rejects_connections_even_with_valid_binding(tmp_path, db_names):
    """已绑定库同样核验未知连接（与 database_safely_handled 判定一致）。"""
    tool = _load_db_tool()
    manifest = tool.read_manifest(INSTANCES[0][1])
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text, package_id text,"
                     " package_version text, contract text)")
        conn.execute("INSERT INTO foundation_instance_binding VALUES (1, %s, %s, %s, %s)",
                     ("review-lab", manifest.id, manifest.version, tool.CONTRACT))
    other = psycopg.connect(plain_dsn(name), autocommit=True)
    try:
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            _guard_env(tmp_path, {name: _full_entry(tool, admin, name)})
            try:
                with pytest.raises(SystemExit, match="未核验的客户端连接"):
                    tool.drop_guard(admin, name, "review-lab", manifest)
                assert other.execute("SELECT 1").fetchone() == (1,)
            finally:
                os.environ.pop("CF_LEDGER_FILE", None)
    finally:
        other.close()
    # 连接关闭后：完整绑定库仍可按受控流程清理（正向）
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        _guard_env(tmp_path, {name: _full_entry(tool, admin, name)})
        try:
            tool.drop_guard(admin, name, "review-lab", manifest)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)
