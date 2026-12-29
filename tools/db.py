#!/usr/bin/env python3
"""建实例数据库 / 迁移 / 合成数据初始化 / 清理。

F04：migrate 在任何迁移前先用 check_existing_binding 验证库归属；错绑明确
拒绝且不改变原库（与服务启动共用同一入口）。

F05：create 把实际创建的库登记到 run/ledger.json；drop 只删除账本中有登记
的库。账本之外的对象（复用的、他人创建的、本工具早期未登记时代创建的）
一律拒绝删除并明确说明；人工确认归属后可先 adopt 登记再删除。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import psycopg
from psycopg import sql

PRODUCT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PRODUCT_ROOT / "backend"))

from foundation.contracts import read_instances, read_manifest  # noqa: E402
from foundation.migrator import bootstrap_binding, check_existing_binding, run_migrations  # noqa: E402
from foundation import CONTRACT  # noqa: E402

SAFE_DB = re.compile(r"^cf_product_[a-z0-9_]{1,40}$")
ADMIN_URL = os.environ.get("CF_DB_ADMIN_URL",
                           "postgresql://cf_product:cf_product_local@127.0.0.1:55441/postgres")
LEDGER = PRODUCT_ROOT / "tools" / "ledger.py"


def db_name(instance_id: str) -> str:
    name = "cf_product_" + instance_id.replace("-", "_")
    if not SAFE_DB.fullmatch(name):
        raise SystemExit(f"拒绝操作非本产品前缀的数据库: {name}")
    return name


def ledger(*args: str) -> None:
    subprocess.run([sys.executable, str(LEDGER), *args], check=True)


def ledger_db_entry(name: str) -> dict | None:
    result = subprocess.run([sys.executable, str(LEDGER), "db-entry", name],
                            capture_output=True, text=True)
    return json.loads(result.stdout) if result.stdout.strip() else None


def ledger_container_entry(name: str) -> dict | None:
    result = subprocess.run([sys.executable, str(LEDGER), "container-entry", name],
                            capture_output=True, text=True)
    return json.loads(result.stdout) if result.stdout.strip() else None


def admin_locator() -> str:
    """数据库服务定位（host:port），用于识别换服务后的同名库误删。"""
    match = re.search(r"@([^/:]+):(\d+)/", ADMIN_URL)
    return f"{match.group(1)}:{match.group(2)}" if match else ADMIN_URL


def system_identifier(admin) -> str:
    """PostgreSQL 服务级不可变身份：同地址重建/替换的服务此值不同（R3-03）。"""
    return str(admin.execute("SELECT system_identifier FROM pg_control_system()").fetchone()[0])


def database_url(instance_id: str, name: str) -> str:
    env = os.environ.get(f"CF_DB_URL_{instance_id.replace('-', '_').upper()}")
    if env:
        return env
    # CF-WO-003：由 ADMIN_URL 的服务基址派生（支持重定向到自行新建的隔离服务）
    base = ADMIN_URL.rsplit("/", 1)[0]
    base = base.replace("postgresql://", "postgresql+psycopg://", 1)
    return f"{base}/{name}"


def drop_guard(admin, name: str, instance_id: str, manifest=None) -> None:
    """R4-03：删除前核验资源真实身份与完整归属；信息不足、服务替换、账本矛盾
    或库内有未核验对象时拒绝并保留。不得仅凭名称、通用标签、空绑定表、底座
    命名前缀或缺字段旧账本放行。

    核验顺序（任何一步不满足都保留并拒绝）：
    1. 账本有登记且必要身份字段齐全，登记实例与请求实例一致；
    2. 当前数据库服务定位与登记一致；
    3. 先核验 PostgreSQL 服务标识（system_identifier）——在已核验为同一服务
       后"库不存在"才可按规则清账；替换/未知服务上查不到库不得抹掉旧账本；
    4. 库 oid 与登记一致（防同名替换）；
    5. 库内绑定完整匹配本实例的领域包/版本/契约，或库为可证明的空壳
       （经完整对象枚举确无任何用户对象；plpgsql 默认扩展除外）。
    """
    entry = ledger_db_entry(name)
    if entry is None:
        raise SystemExit(
            f"拒绝删除 {name}：账本中没有本工具创建它的记录。"
            "无法证明归属时保留资源；确认后可先 adopt 登记再删除。")
    # 必要身份字段必须齐全：缺字段的旧账本不得自动升级为已证明归属
    missing = [field for field in ("admin", "oid", "system_id") if not entry.get(field)]
    if missing:
        raise SystemExit(
            f"拒绝删除 {name}：账本登记缺少身份字段（{', '.join(missing)}），"
            "无法证明该库仍为本轮创建的对象。旧账本不自动升级；请人工核对后再处理。")
    if entry.get("instance") != instance_id:
        raise SystemExit(
            f"拒绝删除 {name}：账本登记实例（{entry.get('instance')}）与请求实例"
            f"（{instance_id}）不一致，归属矛盾，保留。")
    if entry["admin"] != admin_locator():
        raise SystemExit(
            f"拒绝删除 {name}：数据库服务定位与登记不一致"
            f"（登记 {entry['admin']}，当前 {admin_locator()}），疑似换服务后的同名对象。")
    # 先核验服务身份，再判断库在该已核验服务上是否存在（R4-03/S10）：
    # 不同或未知服务上"查不到库"不得抹除旧账本。
    current_system = system_identifier(admin)
    if current_system != str(entry["system_id"]):
        raise SystemExit(
            f"拒绝删除 {name}：PostgreSQL 服务标识与登记不一致（登记 {entry['system_id']}，"
            f"当前 {current_system}）。同地址同 oid 也可能是替换后的服务，归属不可核验。")
    current_oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s",
                                (name,)).fetchone()
    if current_oid is None:
        # 已核验为同一服务且库确实消失：按明确规则记录结果并清理账本
        ledger("forget-db", name)
        print(f"{name} 在已核验的同一服务上已不存在；仅清理账本登记")
        return
    if current_oid[0] != entry["oid"]:
        raise SystemExit(
            f"拒绝删除 {name}：数据库 oid 与登记不一致（登记 {entry['oid']}，"
            f"当前 {current_oid[0]}），疑似同名替换的新对象，归属不可核验。")
    # 绑定须完整匹配本实例（实例/领域包/版本/契约缺一不可），或库为可证明空壳
    sync_url = ADMIN_URL.rsplit("/", 1)[0] + "/" + name
    with psycopg.connect(sync_url, autocommit=True) as conn:
        binding_table = conn.execute(
            "SELECT to_regclass('public.foundation_instance_binding')").fetchone()[0]
        binding_row = None
        if binding_table is not None:
            try:
                binding_row = conn.execute(
                    "SELECT instance_id, package_id, package_version, contract "
                    "FROM foundation_instance_binding WHERE singleton = 1").fetchone()
            except Exception:
                binding_row = None  # 残缺/伪造的绑定表不算有效绑定
        if binding_row is not None:
            expected = (instance_id, manifest.id, manifest.version, CONTRACT) \
                if manifest is not None else None
            if expected is None or tuple(binding_row) != expected:
                raise SystemExit(
                    f"拒绝删除 {name}：库内绑定（{'/'.join(str(v) for v in binding_row)}）"
                    "与当前实例的领域包/版本/契约不一致，保留。")
        else:
            # 无有效绑定：只有严格清单下确无任何用户对象的空壳才可清理；
            # 其他 schema 对象、视图/物化视图/序列/函数/类型/扩展、含数据的
            # 底座前缀表一律拒绝（R4-03/S06）。
            from foundation.migrator import shell_objects
            objects = shell_objects(conn)
            if objects:
                raise SystemExit(
                    f"拒绝删除 {name}：库内没有有效绑定记录且存在对象"
                    f"（如 {', '.join(objects[:5])}{'…' if len(objects) > 5 else ''}），"
                    "不能证明为空壳，归属不可核验，保留。")
    # R5-05/R6-03：账本身份、有效绑定与空库都不能证明其他客户端连接归属——
    # 存在未核验连接时一律保留并拒绝（对绑定库同样适用，与
    # database_safely_handled 的判定一致；本函数自己的临时连接已随 with 关闭）
    busy = admin.execute(
        "SELECT pid, usename FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid()",
        (name,)).fetchall()
    if busy:
        raise SystemExit(
            f"拒绝删除 {name}：存在 {len(busy)} 个未核验的客户端连接"
            f"（如 pid {busy[0][0]}），不得用 FORCE 或删容器间接断开。请人工核对后处理。")


def _load_manifests() -> dict:
    instances = read_instances(PRODUCT_ROOT / "config" / "instances.json")
    return {cfg.id: read_manifest(root) for cfg, root in instances}


def database_safely_handled(admin, name: str, entry: dict | None, manifests: dict) -> bool:
    """该库是否已被安全处理（R5-04）：账本登记、必要身份字段齐全（含实例）、
    身份与现场一致、内容状态可证明（完整绑定属于登记实例的当前领域包/版本/
    契约，或严格空壳）、无未核验客户端连接。"名字在账本里"或物理身份齐全都
    不等于已安全处理。"""
    from foundation.migrator import shell_objects
    if not entry:
        return False
    if not all(entry.get(field) for field in ("instance", "admin", "oid", "system_id")):
        return False
    if entry["admin"] != admin_locator():
        return False
    if str(entry["system_id"]) != system_identifier(admin):
        return False
    row = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()
    if row is None or row[0] != entry["oid"]:
        return False
    manifest = manifests.get(entry["instance"])
    if manifest is None:
        return False  # 登记实例不在当前配置：归属不可核验
    sync_url = ADMIN_URL.rsplit("/", 1)[0] + "/" + name
    try:
        with psycopg.connect(sync_url, connect_timeout=5, autocommit=True) as conn:
            binding_table = conn.execute(
                "SELECT to_regclass('public.foundation_instance_binding')").fetchone()[0]
            binding_row = None
            if binding_table is not None:
                try:
                    binding_row = conn.execute(
                        "SELECT instance_id, package_id, package_version, contract "
                        "FROM foundation_instance_binding WHERE singleton = 1").fetchone()
                except Exception:
                    binding_row = None
            if binding_row is not None:
                if tuple(binding_row) != (entry["instance"], manifest.id,
                                          manifest.version, CONTRACT):
                    return False  # 错绑：不属于登记实例的当前包/契约
            elif shell_objects(conn):
                return False  # 无有效绑定且非严格空壳：未核验对象/数据
    except Exception:
        return False  # 无法连接/核验：保守视为未处理
    busy = admin.execute(
        "SELECT 1 FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid() LIMIT 1",
        (name,)).fetchone()
    return busy is None  # 有未核验连接：不得经删容器间接断开


def unverified_service_databases(admin) -> list[str]:
    """R5-04：核对数据库服务上除模板外的全部库是否都已被安全处理。

    返回未核验/未安全处理的库列表（服务不可达抛异常）。默认 postgres 库只在
    确实无用户对象时才视为安全；其余库须通过 database_safely_handled 核验。
    """
    from foundation.migrator import shell_objects
    manifests = _load_manifests()
    names = [row[0] for row in admin.execute(
        "SELECT datname FROM pg_database WHERE NOT datistemplate")]
    extras: list[str] = []
    for name in names:
        if name == "postgres":
            # 默认库：确实无用户数据才可视为安全；含用户对象必须人工核验
            try:
                with psycopg.connect(ADMIN_URL, connect_timeout=5, autocommit=True) as conn:
                    if not shell_objects(conn):
                        continue
            except Exception:
                pass
            extras.append(name)
            continue
        if not database_safely_handled(admin, name, ledger_db_entry(name), manifests):
            extras.append(name)
    return extras


def check_container_correspondence(admin, container_name: str) -> str:
    """R5-04：证明所查 PostgreSQL 服务对应将被处理的容器；返回登记的容器 ID。

    账本容器登记必须有服务定位与服务标识（bootstrap 在创建容器时记录），且
    与当前 ADMIN_URL 的现场一致；缺字段的旧账本不自动升级，保留并拒绝。
    """
    entry = ledger_container_entry(container_name)
    if entry is None:
        raise SystemExit(f"容器 {container_name} 无账本登记：归属不可核验，保留。")
    if not entry.get("container_id"):
        raise SystemExit(f"容器 {container_name} 账本登记缺少不可变 ID：保留并拒绝。")
    if not entry.get("admin") or not entry.get("system_id"):
        raise SystemExit(
            f"容器 {container_name} 账本登记缺少服务身份（admin/system_id）："
            "无法证明所查数据库服务对应该容器，保留并拒绝。")
    if entry["admin"] != admin_locator():
        raise SystemExit(
            f"容器 {container_name} 的服务定位（{entry['admin']}）与当前 "
            f"ADMIN_URL（{admin_locator()}）不一致：保留并拒绝。")
    current = system_identifier(admin)
    if str(entry["system_id"]) != current:
        raise SystemExit(
            f"容器 {container_name} 的服务标识与现场不一致（登记 {entry['system_id']}，"
            f"当前 {current}）：所查服务不对应目标容器，保留并拒绝。")
    return str(entry["container_id"])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["create", "migrate", "drop", "adopt",
                                           "check-service", "check-container"])
    parser.add_argument("--container", default="cf-product-db",
                        help="check-container 的目标容器名")
    parser.add_argument("--instance", default=None,
                        help="实例标识（check-service 以外必填）")
    parser.add_argument("--database", default=None,
                        help="显式库名（仍须匹配安全命名；默认按实例派生，供隔离测试使用）")
    args = parser.parse_args()
    env_file = PRODUCT_ROOT / "config" / "dev.env"
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip())
    if args.action == "check-service":
        # R4-04/S08/R5-04：供 teardown.sh 统一核验"该数据库服务上是否还有未
        # 安全处理的库"，使用与实际操作一致的活动账本（CF_LEDGER_FILE）。
        with psycopg.connect(ADMIN_URL, connect_timeout=5, autocommit=True) as admin:
            extras = unverified_service_databases(admin)
        if extras:
            print(" ".join(extras))
        return
    if args.action == "check-container":
        # R5-04：证明所查数据库服务与目标容器对应（账本记录的服务定位与标识）
        with psycopg.connect(ADMIN_URL, connect_timeout=5, autocommit=True) as admin:
            print(check_container_correspondence(admin, args.container))
        return
    if not args.instance:
        raise SystemExit("该操作需要 --instance")
    instances = {cfg.id: root for cfg, root in read_instances(PRODUCT_ROOT / "config" / "instances.json")}
    if args.instance not in instances:
        raise SystemExit(f"实例未配置: {args.instance}")
    root = instances[args.instance]
    manifest = read_manifest(root)
    if args.database:
        if not SAFE_DB.fullmatch(args.database):
            raise SystemExit(f"拒绝操作非本产品前缀的数据库: {args.database}")
        name = args.database
    else:
        name = db_name(args.instance)
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        if args.action == "create":
            exists = admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone()
            if exists:
                print(f"数据库已存在: {name}（未登记归属，清理脚本不会删除它；"
                      "确认是本工具创建的可执行 adopt 登记）")
            else:
                admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s",
                                    (name,)).fetchone()[0]
                system_id = system_identifier(admin)
                ledger("record-db", name, args.instance, admin_locator(), str(oid),
                       system_id)
                print(f"已创建并登记: {name} (oid {oid}, service {system_id})")
        elif args.action == "adopt":
            row = admin.execute("SELECT oid FROM pg_database WHERE datname=%s",
                                (name,)).fetchone()
            if row is None:
                raise SystemExit(f"数据库不存在: {name}")
            system_id = system_identifier(admin)
            ledger("record-db", name, args.instance, admin_locator(), str(row[0]), system_id)
            print(f"已人工登记归属: {name} (oid {row[0]})（之后的 drop 允许删除它）")
        elif args.action == "drop":
            drop_guard(admin, name, args.instance, manifest)
            try:
                # R5-05：不使用 FORCE——未核验连接不得被强制断开；检查到删除间
                # 新接入的连接由 PostgreSQL 自身的连接锁拒绝 DROP（异常路径保留
                # 库与账本并非零退出）
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(
                    sql.Identifier(name)))
            except Exception as exc:
                # 删除失败：保留数据库与账本登记，明确非零退出（R4-04/R5-05）
                raise SystemExit(f"删除 {name} 失败（{type(exc).__name__}）：保留数据库与账本登记") from exc
            ledger("forget-db", name)
            print(f"已删除账本登记且身份一致的数据库: {name}")
        elif args.action == "migrate":
            url = database_url(args.instance, name)
            # R2-02/F04：绑定验证先于任何迁移；未绑定非空库拒绝接管；
            # 空库在串行保护下完成公共迁移并登记唯一绑定（并发竞争者无法借未登记窗口写入）
            check_existing_binding(url, args.instance, manifest.id, manifest.version, CONTRACT)
            bootstrap_binding(url, args.instance, manifest.id, manifest.version, CONTRACT,
                              PRODUCT_ROOT / "backend/foundation/migrations",
                              "cf_foundation_alembic_version")
            # 已绑定库的公共命名空间升级（幂等；新建库在 bootstrap 内已完成）
            run_migrations(url, PRODUCT_ROOT / "backend/foundation/migrations",
                           "cf_foundation_alembic_version")
            run_migrations(url, root / "migrations",
                           f"cf_domain_{manifest.id}_alembic_version")
            print(f"迁移完成: {url.rsplit('/', 1)[-1]} (foundation + {manifest.id})")


if __name__ == "__main__":
    main()
