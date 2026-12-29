"""迁移入口：复用成熟迁移组件 Alembic，按命名空间分别升级。

- 公共表使用 `foundation/migrations`，版本表 `cf_foundation_alembic_version`。
- 每个领域包提供自己的 `migrations` 目录与版本表 `cf_domain_<包>_alembic_version`；
  领域业务表、字段含义与数据变更由领域自己编写，底座只提供受控入口。
- 实例启动或 `tools/migrate.py` 调用 `run_migrations`；迁移用同步连接执行，
  由调用方放入线程或使用 CLI；失败抛异常即中止启动。
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

LOCK_KEY = 62864001  # 每个数据库会话串行化首次迁移/绑定


def run_migrations(database_url: str, script_location: Path, version_table: str,
                   revision: str = "head") -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(script_location).resolve()))
    cfg.set_main_option("sqlalchemy.url", database_url)
    cfg.set_main_option("version_table", version_table)
    command.upgrade(cfg, revision)


def installed_versions(database_url: str, version_table: str) -> list[str]:
    import psycopg

    with psycopg.connect(database_url.replace("postgresql+psycopg://", "postgresql://"),
                         autocommit=True) as conn:
        try:
            rows = conn.execute(f'SELECT version_num FROM "{version_table}"').fetchall()
        except psycopg.errors.UndefinedTable:
            return []
    return [row[0] for row in rows]


def check_existing_binding(database_url: str, instance_id: str, package_id: str,
                           package_version: str, contract: str) -> None:
    """在任何迁移/初始化写入之前，只读验证库归属（快速拒绝路径）。

    - 已绑定其他实例/领域包/契约：拒绝，且不对原库做任何写入。
    - 已绑定同一实例但领域包版本不一致：拒绝（本切片要求先处理待确认动作再升级）。
    - 无绑定登记：交给 bootstrap_binding 在串行保护下处理（空库登记/非空拒绝）。

    服务启动与 tools/db.py 的独立迁移命令共用本入口，保证两个入口行为一致。
    """
    import psycopg

    url = database_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url, autocommit=True) as conn:
        row = _read_binding(conn)
    if row is None:
        return
    bound_instance, bound_package, bound_version, bound_contract = row
    if bound_instance != instance_id or bound_package != package_id or bound_contract != contract:
        raise RuntimeError(
            f"该数据库已绑定到其他实例/领域包（{bound_instance}/{bound_package}），"
            "与当前配置不一致。拒绝启动/迁移，且未对该库做任何写入。")
    if bound_version != package_version:
        raise RuntimeError(
            f"领域包版本与库内登记不一致: 库={bound_version} 配置={package_version}；"
            "本切片要求先处理待确认动作再升级")


def _read_binding(conn) -> tuple[str, str, str, str] | None:
    has_table = conn.execute(
        "SELECT to_regclass('public.foundation_instance_binding')").fetchone()[0]
    if has_table is None:
        return None
    try:
        return conn.execute(
            "SELECT instance_id, package_id, package_version, contract "
            "FROM foundation_instance_binding WHERE singleton = 1").fetchone()
    except Exception:
        # 残缺/伪造的绑定表不算有效绑定：交给后续"无法验证来源"检查拒绝（R3-02）
        return None


# 公共底座受控初始化的预期对象（真实迁移产物 + 版本表）：从公共元数据推导，
# 与迁移文件同源，避免硬编码清单漂移。
def expected_foundation_objects() -> set[str]:
    """公共迁移在 public schema 创建的全部表名（含绑定表与版本表）。"""
    from .data import Base
    from . import actions as _actions
    names = {table.name for table in Base.metadata.tables.values()}
    names.update(table.name for table in _actions.ActionBase.metadata.tables.values())
    names.add("cf_foundation_alembic_version")
    return names


# R4-02：判定"空库/未核验对象"的完整对象范围。除系统默认对象（pg_catalog/
# information_schema/pg_*/pg_toast）外，枚举：额外 schema（空 schema 也算
# 非默认残留）、全部 schema 的表、视图、物化视图、序列、外部表、用户函数/
# 过程、用户类型与非默认扩展。公共迁移预期集表自身的附属对象（serial 序列、
# 表复合类型及其数组类型）不算未核验残留；其余任一类目录查询失败（权限不足
# 等）按"无法可靠识别"保守拒绝，绝不把未枚举对象当成空库。服务启动与迁移
# CLI 共用本判断。
def _object_queries() -> tuple:
    expected = sorted(expected_foundation_objects())
    names = ", ".join("'%s'" % n.replace("'", "''") for n in expected)
    return (
        ("schema", "SELECT nspname FROM pg_namespace "
                   "WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'"
                   " AND nspname <> 'public'"),
        ("table", "SELECT ns.nspname||'.'||cls.relname FROM pg_class cls "
                  "JOIN pg_namespace ns ON ns.oid = cls.relnamespace "
                  "WHERE cls.relkind IN ('r','p') AND ns.nspname NOT LIKE 'pg\\_%' "
                  "AND ns.nspname <> 'information_schema'"),
        ("view", "SELECT schemaname||'.'||viewname FROM pg_views "
                 "WHERE schemaname NOT IN ('pg_catalog','information_schema')"),
        ("matview", "SELECT schemaname||'.'||matviewname FROM pg_matviews "
                    "WHERE schemaname NOT IN ('pg_catalog','information_schema')"),
        ("sequence", "SELECT ns.nspname||'.'||cls.relname FROM pg_class cls "
                     "JOIN pg_namespace ns ON ns.oid = cls.relnamespace "
                     "WHERE cls.relkind = 'S' AND ns.nspname NOT LIKE 'pg\\_%' "
                     "AND ns.nspname <> 'information_schema' "
                     # 公共预期集表自身的 serial 序列（按依赖关系精确匹配，d.objid
                     # 必须指向本序列——不能因库内存在任何预期集附属序列就把
                     # 无关序列一概排除，R5-02/R5-03）
                     "AND NOT EXISTS (SELECT 1 FROM pg_depend d "
                     "JOIN pg_class t ON t.oid = d.refobjid "
                     "JOIN pg_namespace tn ON tn.oid = t.relnamespace "
                     "WHERE d.objid = cls.oid AND d.classid = 'pg_class'::regclass "
                     "AND d.refclassid = 'pg_class'::regclass "
                     "AND d.deptype IN ('a','i') AND tn.nspname = 'public' "
                     f"AND t.relname IN ({names}))"),
        ("foreign_table", "SELECT foreign_table_schema||'.'||foreign_table_name "
                          "FROM information_schema.foreign_tables "
                          "WHERE foreign_table_schema NOT IN ('pg_catalog','information_schema')"),
        ("function", "SELECT n.nspname||'.'||p.proname FROM pg_proc p "
                     "JOIN pg_namespace n ON n.oid = p.pronamespace "
                     "WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'"),
        ("type", "SELECT n.nspname||'.'||t.typname FROM pg_type t "
                 "JOIN pg_namespace n ON n.oid = t.typnamespace "
                 "WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema' "
                 # 按依赖关系排除关系自身的复合类型及其数组类型；
                 # 下划线开头的用户类型（枚举等）不算附属对象（R5-03）
                 "AND NOT EXISTS (SELECT 1 FROM pg_class c "
                 "JOIN pg_namespace cn ON cn.oid = c.relnamespace "
                 "WHERE c.reltype = t.oid AND c.relkind IN ('r','p','v','m','f') "
                 "AND cn.nspname NOT LIKE 'pg\\_%' AND cn.nspname <> 'information_schema') "
                 "AND NOT EXISTS (SELECT 1 FROM pg_type e JOIN pg_class c ON c.reltype = e.oid "
                 "JOIN pg_namespace cn ON cn.oid = c.relnamespace "
                 "WHERE t.typelem = e.oid AND c.relkind IN ('r','p','v','m','f') "
                 "AND cn.nspname NOT LIKE 'pg\\_%' AND cn.nspname <> 'information_schema')"),
        # plpgsql 是 PostgreSQL 新库的默认扩展，不计为用户对象
        ("extension", "SELECT extname FROM pg_extension WHERE extname <> 'plpgsql'"),
    )


# R4-03：删库"空壳"判断的严格清单——任何用户可见对象（含公共样式表的残留、
# 序列/函数/类型/扩展/空 schema）都使库不构成空壳；只有完全无用户对象的
# 新建库才算。与初始化判断共用同一套保守失败语义。
_SHELL_QUERIES = (
    ("schema", "SELECT nspname FROM pg_namespace "
               "WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'"
               " AND nspname <> 'public'"),
    ("relation", "SELECT n.nspname||'.'||c.relname FROM pg_class c "
                 "JOIN pg_namespace n ON n.oid = c.relnamespace "
                 "WHERE c.relkind IN ('r','p','v','m','S','f') "
                 "AND n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'"),
    ("function", "SELECT n.nspname||'.'||p.proname FROM pg_proc p "
                 "JOIN pg_namespace n ON n.oid = p.pronamespace "
                 "WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'"),
    ("type", "SELECT n.nspname||'.'||t.typname FROM pg_type t "
             "JOIN pg_namespace n ON n.oid = t.typnamespace "
             "WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema' "
             # 按依赖关系排除关系自身的复合类型及其数组类型；
             # 下划线开头的用户类型不算附属对象（R5-03）
             "AND NOT EXISTS (SELECT 1 FROM pg_class c "
             "JOIN pg_namespace cn ON cn.oid = c.relnamespace "
             "WHERE c.reltype = t.oid AND c.relkind IN ('r','p','v','m','f') "
             "AND cn.nspname NOT LIKE 'pg\\_%' AND cn.nspname <> 'information_schema') "
             "AND NOT EXISTS (SELECT 1 FROM pg_type e JOIN pg_class c ON c.reltype = e.oid "
             "JOIN pg_namespace cn ON cn.oid = c.relnamespace "
             "WHERE t.typelem = e.oid AND c.relkind IN ('r','p','v','m','f') "
             "AND cn.nspname NOT LIKE 'pg\\_%' AND cn.nspname <> 'information_schema')"),
    ("extension", "SELECT extname FROM pg_extension WHERE extname <> 'plpgsql'"),
)


def shell_objects(conn) -> list[str]:
    """严格空壳清单：任何用户对象都返回条目（保守；查询失败同样拒绝）。"""
    objects: list[str] = []
    for label, query in _SHELL_QUERIES:
        try:
            objects.extend(f"{label}:{row[0]}" for row in conn.execute(query))
        except Exception as exc:
            raise RuntimeError(
                f"无法可靠枚举数据库对象类别（{label}: {type(exc).__name__}）；"
                "不能证明为空壳，拒绝清理，请先人工核对") from exc
    return sorted(objects)


def _non_system_objects(conn) -> list[str]:
    objects: list[str] = []
    for label, query in _object_queries():
        try:
            objects.extend(f"{label}:{row[0]}" for row in conn.execute(query))
        except Exception as exc:
            # 权限不足或目录形态无法可靠识别：保守拒绝，不当作空库（R4-02/S04）
            raise RuntimeError(
                f"无法可靠枚举数据库对象类别（{label}: {type(exc).__name__}）；"
                "来源不可判别的库拒绝接管，请先人工核对") from exc
    return sorted(objects)





def bootstrap_binding(database_url: str, instance_id: str, package_id: str,
                      package_version: str, contract: str,
                      foundation_dir: Path, version_table: str) -> str:
    """R2-02：在任何领域写入之前，串行确定库归属。返回 "bound"（已登记）或 "fresh"（本轮登记）。

    - 已绑定本实例：核对一致后返回（快速拒绝错绑由 check_existing_binding 负责）。
    - 未绑定且确实为空（无任何用户对象）：在会话级咨询锁内完成公共迁移并登记
      唯一绑定；并发竞争者串行等待后见到已登记绑定。
    - 未绑定但存在**任何**用户对象（他人业务数据、函数/类型/扩展/空 schema、
      伪底座表/含数据或全空的底座样式表、迁移 stamp、另一实例公共数据、
      来源不明的中断残留）：一律拒绝认领并说明，不做任何写入，保留并提示
      人工核对（R6-01：空表名、版本标记或完整形状都不构成归属证明；本切片
      不建设中断残留的自动恢复或阶段证明系统——确属本轮创建的临时库可按
      项目资源保护约定人工处理后重试）。

    服务启动与 tools/db.py 的独立迁移命令共用本入口。
    """
    import psycopg

    url = database_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(62864001)")
        try:
            # 等待锁期间可能有竞争者完成登记：在锁内重新读取绑定
            row = _read_binding(conn)
            if row is not None:
                bound_instance, bound_package, bound_version, bound_contract = row
                if (bound_instance, bound_package, bound_contract) != (
                        instance_id, package_id, contract):
                    raise RuntimeError(
                        f"该数据库已绑定到其他实例/领域包（{bound_instance}/{bound_package}），"
                        "与当前配置不一致。拒绝启动/迁移，且未对该库做任何写入。")
                if bound_version != package_version:
                    raise RuntimeError(
                        f"领域包版本与库内登记不一致: 库={bound_version} 配置={package_version}；"
                        "本切片要求先处理待确认动作再升级")
                return "bound"
            objects = _non_system_objects(conn)
            if objects:
                raise RuntimeError(
                    "数据库未登记实例绑定且已包含无法验证来源的对象（"
                    f"{', '.join(objects[:5])}{'…' if len(objects) > 5 else ''}）。"
                    "来源不明时不凭空表名、版本标记或完整形状自动认领；"
                    "拒绝启动/迁移且未对该库做任何写入，请人工确认归属并处理既有数据。")
            # 确认无用户的空库：完成公共迁移并登记唯一绑定
            run_migrations(database_url, foundation_dir, version_table)
            conn.execute(
                "INSERT INTO foundation_instance_binding"
                " (singleton, instance_id, package_id, package_version, contract)"
                " VALUES (1, %s, %s, %s, %s) ON CONFLICT (singleton) DO NOTHING",
                (instance_id, package_id, package_version, contract))
            row = _read_binding(conn)
            if row is None or (row[0], row[1], row[3]) != (instance_id, package_id, contract):
                bound = f"{row[0]}/{row[1]}" if row else "缺失"
                raise RuntimeError(
                    f"实例绑定登记失败或与并发登记冲突（当前登记: {bound}）。拒绝启动/迁移。")
            return "fresh"
        finally:
            conn.execute("SELECT pg_advisory_unlock(62864001)")
