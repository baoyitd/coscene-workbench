"""第四轮整改回归（R4-01 至 R4-05）：受控事务入口与词法、未绑定库完整对象
识别与可证明初始化归属、删库身份/绑定/空壳核验、共享服务与容器清理、
草稿基准/回读次序/敏感字段脱敏。

围绕机制补正反回归，不只对报告中的特定字符串或样例打补丁；全部使用随机
临时库、伪命令与合成标记，负向删库只调用保护逻辑，不执行真实 DROP。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from conftest import ADMIN_DSN, INSTANCES, USERS, dsn, login, new_session, sync_dsn, wait_run
from sqlalchemy import DDL, Integer, literal_column, select, text

PRODUCT = Path(__file__).resolve().parents[2]


def plain_dsn(name: str) -> str:
    # CF-WO-003：由 conftest 的服务基址派生（支持 CF_DB_ADMIN_URL 重定向）
    return sync_dsn(name)


async def _boot(cfg, root, name):
    from foundation.instance import create_instance_app
    app = create_instance_app(cfg, root, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        pass


def _load_db_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location("cf_r4_db_tool_test", PRODUCT / "tools/db.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _review_manifest(tool):
    (_cfg, root), _ = INSTANCES
    return tool.read_manifest(root)


# --------------------------------------------------------------- R4-01 受控事务入口

R4_REJECT_FORMS = [
    "SELECT E'\\'--'; COMMIT",                   # E 字符串反斜线转义藏 COMMIT
    "SELECT 1 AS alias$tag$; COMMIT; -- $tag$",  # 标识符内 $tag$ 不是 dollar 引用
    "SELECT 1; -- ordinary comment\rCOMMIT",     # CR 行结束注释
]

R4_ALLOW_FORMS = [
    "SELECT E'\\'--'",
    "SELECT 1 AS alias$tag$",
    "SELECT $tag$; not boundary $tag$; SELECT 2",
    "SELECT 'a\rb'; SELECT 2",
]


@pytest.mark.parametrize("statement", R4_REJECT_FORMS)
def test_sql_lexer_rejects_r4_escape_forms(statement):
    from foundation.actions import DomainCommitNotAllowed, reject_tx_control_sql
    with pytest.raises(DomainCommitNotAllowed):
        reject_tx_control_sql(text(statement))


@pytest.mark.parametrize("statement", R4_ALLOW_FORMS)
def test_sql_lexer_allows_r4_benign_forms(statement):
    from foundation.actions import reject_tx_control_sql
    reject_tx_control_sql(text(statement))


def test_controlled_entry_supported_object_scope():
    """TextualSelect/Select 后缀/DDL：对底层 SQL 作同一校验；未知对象明确拒绝。"""
    from foundation.actions import DomainCommitNotAllowed, reject_tx_control_sql

    with pytest.raises(DomainCommitNotAllowed):
        reject_tx_control_sql(text("SELECT 7 AS n; COMMIT").columns(n=Integer))
    with pytest.raises(DomainCommitNotAllowed):
        reject_tx_control_sql(select(literal_column("7")).suffix_with("; COMMIT"))
    with pytest.raises(DomainCommitNotAllowed):
        reject_tx_control_sql(DDL("COMMIT"))
    with pytest.raises(DomainCommitNotAllowed):
        reject_tx_control_sql(object())
    with pytest.raises(DomainCommitNotAllowed):
        reject_tx_control_sql(42)
    # 合法包装与 ORM 数据子句照常可用
    reject_tx_control_sql(text("SELECT 7 AS n").columns(n=Integer))
    reject_tx_control_sql(select(literal_column("7")))
    reject_tx_control_sql(text("SELECT :value AS n"))


async def test_hidden_rollback_cannot_fake_success(pair):
    """先写业务再试图 ROLLBACK 且领域正常返回：执行前拒绝，不得 200/committed。

    直接核对 PostgreSQL 正式行、动作状态/回执、运行状态、审计与成功消息：
    既不能部分提交，也不能制造虚假成功（R4-01/S01 第二面）。
    """
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    response = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-rollback", "scene_id": "review_lab.suggest_note", "prompt": "原子性",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "回滚验证"}, "draft_base_version": "1"},
        "delay_ms": 10})
    run = await wait_run(alice, response.json()["id"], {"waiting_action"})
    action_id = run["action"]["id"]
    original = app.state.domain.apply

    async def attempt(tx, actor, operation, target, payload):
        result = await original(tx, actor, operation, target, payload)
        await tx.scalar(text("SELECT 1; -- hide\rROLLBACK"))
        return result  # 领域正常返回：不能因此产生成功回执

    app.state.domain.apply = attempt
    try:
        before = (await alice.get("/api/business/documents/001")).json()
        response = await alice.post(f"/api/actions/{action_id}/decision",
                                    json={"decision": "confirm"})
    finally:
        app.state.domain.apply = original
    assert response.status_code == 503
    after = (await alice.get("/api/business/documents/001")).json()
    assert after == before  # 业务未写入
    action = (await alice.get(f"/api/actions/{action_id}")).json()
    assert action["status"] == "pending" and action["receipt"] is None
    run_state = (await alice.get(f"/api/runs/{run['id']}")).json()
    assert run_state["status"] == "waiting_action"
    with psycopg.connect(plain_dsn(pair["names"][0])) as conn:
        events = [row[0] for row in conn.execute(
            "SELECT event FROM foundation_audit WHERE action_id=%s", (action_id,)).fetchall()]
    assert "committed" not in events  # 无成功留痕
    messages = (await alice.get(f"/api/sessions/{session}")).json()["messages"]
    assert not any("正式数据已写入" in m["content"] for m in messages)
    # 违约后动作仍可正常重试确认
    retry = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert retry.status_code == 200


@pytest.mark.parametrize("entry", ["execute", "scalar", "scalars", "exec_driver_sql"])
async def test_public_tx_entries_reject_hidden_commit(pair, entry):
    """公开 execute/scalar/scalars/exec_driver_sql 入口对逃逸 COMMIT 同样拒绝。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    response = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": f"r4-{entry}", "scene_id": "review_lab.suggest_note", "prompt": "入口",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "入口验证"}, "draft_base_version": "1"},
        "delay_ms": 10})
    run = await wait_run(alice, response.json()["id"], {"waiting_action"})
    action_id = run["action"]["id"]
    original = app.state.domain.apply

    async def attempt(tx, actor, operation, target, payload):
        await original(tx, actor, operation, target, payload)
        sql = "SELECT 1 AS alias$tag$; COMMIT; -- $tag$"
        if entry == "execute":
            await tx.execute(text(sql))
        elif entry == "scalar":
            await tx.scalar(text(sql))
        elif entry == "scalars":
            await tx.scalars(text(sql))
        else:
            await tx.exec_driver_sql(sql)
        raise RuntimeError("合成的领域后续异常")

    app.state.domain.apply = attempt
    try:
        before = (await alice.get("/api/business/documents/001")).json()
        response = await alice.post(f"/api/actions/{action_id}/decision",
                                    json={"decision": "confirm"})
    finally:
        app.state.domain.apply = original
    assert response.status_code == 503
    assert (await alice.get("/api/business/documents/001")).json() == before
    action = (await alice.get(f"/api/actions/{action_id}")).json()
    assert action["status"] == "pending" and action["receipt"] is None


async def test_exec_driver_sql_normal_read_works(pair):
    """S03：公开 exec_driver_sql 正常读取真正可用且受同一保护。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    response = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-driver", "scene_id": "review_lab.suggest_note", "prompt": "读",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "驱动入口"}, "draft_base_version": "1"},
        "delay_ms": 10})
    run = await wait_run(alice, response.json()["id"], {"waiting_action"})
    action_id = run["action"]["id"]
    original = app.state.domain.apply

    async def attempt(tx, actor, operation, target, payload):
        row = await tx.exec_driver_sql("SELECT note FROM review_lab_documents WHERE id='001'")
        assert row.first() is not None  # 正常读取真正可用
        with pytest.raises(Exception):
            await tx.exec_driver_sql("COMMIT")
        return await original(tx, actor, operation, target, payload)

    app.state.domain.apply = attempt
    try:
        response = await alice.post(f"/api/actions/{action_id}/decision",
                                    json={"decision": "confirm"})
    finally:
        app.state.domain.apply = original
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "committed"


# --------------------------------------------------------------- R4-02 初始化归属

@pytest.mark.parametrize("kind", ["function", "enum_type", "empty_schema", "extension"])
async def test_unbound_code_objects_refused(instances, db_names, kind):
    """仅含自定义函数/枚举类型/空 schema/扩展的未绑定库：拒绝接管且零写入，
    服务与 CLI 同一判断（R4-02/S04）。"""
    (_cfg, review_root), _ = instances
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        if kind == "function":
            conn.execute("CREATE FUNCTION public.synthetic_probe() RETURNS integer "
                         "LANGUAGE sql AS $$ SELECT 42 $$")
        elif kind == "enum_type":
            conn.execute("CREATE TYPE public.synthetic_enum AS ENUM ('a', 'b')")
        elif kind == "empty_schema":
            conn.execute("CREATE SCHEMA legacy_empty")
        else:
            conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    with pytest.raises(RuntimeError, match="无法验证来源|无法可靠枚举"):
        await _boot(_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT to_regclass('public.foundation_instance_binding')"
                            ).fetchone()[0] is None
        assert conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'"
                            ).fetchone()[0] == 0
    # CLI migrate 同一判断：非零退出且不写入（显式指向本测试库，覆盖 dev.env）
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
           "CF_DB_URL_REVIEW_LAB": dsn(name)}
    proc = subprocess.run([sys.executable, "tools/db.py", "--instance", "review-lab",
                           "migrate"], cwd=PRODUCT, env=env,
                          capture_output=True, text=True)
    assert proc.returncode != 0
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT to_regclass('public.foundation_instance_binding')"
                            ).fetchone()[0] is None


async def test_stamp_and_fake_foundation_residue_refused(instances, db_names):
    """只有版本 stamp + 空绑定表 + 伪底座数据表：任何写入前拒绝并保留（S05）。"""
    (_cfg, review_root), _ = instances
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE TABLE cf_foundation_alembic_version "
                     "(version_num varchar(32) PRIMARY KEY)")
        conn.execute("INSERT INTO cf_foundation_alembic_version VALUES ('p0001')")
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text)")
        conn.execute("CREATE TABLE foundation_prior_data (id integer PRIMARY KEY, note text)")
        conn.execute("INSERT INTO foundation_prior_data VALUES (1, 'sentinel')")
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT note FROM foundation_prior_data WHERE id=1"
                            ).fetchone() == ("sentinel",)
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0
        assert conn.execute("SELECT to_regclass('public.foundation_runs')"
                            ).fetchone()[0] is None


async def test_foreign_instance_public_data_refused(instances, db_names):
    """真实公共迁移残留但含另一实例公共数据（审计哨兵）：不得凭版本记录认领。"""
    from foundation.migrator import run_migrations
    (_cfg, review_root), _ = instances
    name = db_names()
    run_migrations(dsn(name), PRODUCT / "backend/foundation/migrations",
                   "cf_foundation_alembic_version")
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("INSERT INTO foundation_audit (instance_id, actor, event, detail)"
                     " VALUES ('foreign-synthetic-instance', 'someone', 'committed', '{}')")
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT count(*) FROM foundation_audit WHERE "
                            "instance_id='foreign-synthetic-instance'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0


async def test_fresh_database_binds_and_restarts(instances, db_names):
    """合法新库正常登记绑定；同实例重启核对一致（正向路径不被新判断破坏）。"""
    (_cfg, review_root), _ = instances
    name = db_names()
    assert await _boot_returns(_cfg, review_root, name) == "fresh"
    assert await _boot_returns(_cfg, review_root, name) == "bound"


async def _boot_returns(cfg, root, name):
    from foundation import CONTRACT
    from foundation.migrator import bootstrap_binding, check_existing_binding
    manifest = _load_db_tool().read_manifest(root)
    url = dsn(name)
    check_existing_binding(url, cfg.id, manifest.id, manifest.version, CONTRACT)
    return await asyncio.to_thread(
        bootstrap_binding, url, cfg.id, manifest.id, manifest.version, CONTRACT,
        PRODUCT / "backend/foundation/migrations", "cf_foundation_alembic_version")


# --------------------------------------------------------------- R4-03 删除前核验

def _guard_env(tmp_path, entries: dict):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"databases": entries, "processes": {}, "containers": {}}))
    os.environ["CF_LEDGER_FILE"] = str(ledger)


def _full_entry(tool, admin, name, instance="review-lab"):
    oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()[0]
    return {"instance": instance, "admin": tool.admin_locator(), "oid": oid,
            "system_id": tool.system_identifier(admin)}


@pytest.mark.parametrize("kind", ["other_schema_table", "view", "matview", "sequence",
                                  "function", "enum_type", "foundation_prefix_data"])
def test_drop_guard_unbound_shell_forms_refused(tmp_path, db_names, kind):
    """无有效绑定时的空壳判断：七类对象形态（含其他 schema 与含数据的前缀表）
    一律拒绝，负向只调用保护逻辑，不执行真实 DROP（R4-03/S06）。"""
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    name = db_names()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin, \
            psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text)")
        if kind == "other_schema_table":
            conn.execute("CREATE SCHEMA legacy_business")
            conn.execute("CREATE TABLE legacy_business.records (id integer)")
        elif kind == "view":
            conn.execute("CREATE VIEW public.v_synthetic AS SELECT 1 AS id")
        elif kind == "matview":
            conn.execute("CREATE MATERIALIZED VIEW public.mv_synthetic AS SELECT 1 AS id")
        elif kind == "sequence":
            conn.execute("CREATE SEQUENCE public.seq_synthetic START 5")
        elif kind == "function":
            conn.execute("CREATE FUNCTION public.f_synthetic() RETURNS integer "
                         "LANGUAGE sql AS $$ SELECT 1 $$")
        elif kind == "enum_type":
            conn.execute("CREATE TYPE public.e_synthetic AS ENUM ('x')")
        else:
            conn.execute("CREATE TABLE foundation_prior_data (id integer PRIMARY KEY, note text)")
            conn.execute("INSERT INTO foundation_prior_data VALUES (1, 'sentinel')")
        _guard_env(tmp_path, {name: _full_entry(tool, admin, name)})
        try:
            with pytest.raises(SystemExit, match="没有有效绑定"):
                tool.drop_guard(admin, name, "review-lab", manifest)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)
        if kind == "foundation_prefix_data":
            assert conn.execute("SELECT note FROM foundation_prior_data WHERE id=1"
                                ).fetchone() == ("sentinel",)


def test_drop_guard_ledger_instance_mismatch_refused(tmp_path, db_names):
    """账本登记实例缺失/矛盾：物理身份齐全也不能放行（R4-03/S07）。"""
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    name = db_names()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        entry = _full_entry(tool, admin, name, instance="pricing-lab")
        _guard_env(tmp_path, {name: entry})
        try:
            with pytest.raises(SystemExit, match="不一致"):
                tool.drop_guard(admin, name, "review-lab", manifest)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


def test_drop_guard_binding_package_contract_checked(tmp_path, db_names):
    """同实例 ID 但领域包/契约错误的绑定：拒绝（S07）。"""
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    name = db_names()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin, \
            psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text, package_id text,"
                     " package_version text, contract text)")
        conn.execute("INSERT INTO foundation_instance_binding VALUES (1, %s, %s, %s, %s)",
                     ("review-lab", "foreign_package", manifest.version, "foreign-contract"))
        _guard_env(tmp_path, {name: _full_entry(tool, admin, name)})
        try:
            with pytest.raises(SystemExit, match="不一致"):
                tool.drop_guard(admin, name, "review-lab", manifest)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


def test_drop_guard_missing_db_on_verified_service_forgets(tmp_path, db_names):
    """已核验同一服务上库确实消失：按规则清账且不抛错（R4-03/S10 正向）。"""
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    name = db_names()
    ledger = tmp_path / "ledger.json"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        entry = _full_entry(tool, admin, name)
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        _guard_env(tmp_path, {name: entry})
        try:
            tool.drop_guard(admin, name, "review-lab", manifest)  # 不抛错
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)
        admin.execute(f'CREATE DATABASE "{name}"')  # 交还夹具清理
    data = json.loads(ledger.read_text())
    assert name not in data["databases"]  # 仅清理账本


def test_drop_guard_missing_db_on_unverified_service_keeps_ledger(tmp_path, db_names):
    """服务标识不符（疑似替换服务）时"查不到库"不得抹除旧账本（S10）。"""
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    name = db_names()
    ledger = tmp_path / "ledger.json"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        entry = _full_entry(tool, admin, name)
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        entry["system_id"] = "99999999999999999999"  # 模拟旧服务的登记
        _guard_env(tmp_path, {name: entry})
        try:
            with pytest.raises(SystemExit, match="服务标识"):
                tool.drop_guard(admin, name, "review-lab", manifest)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)
        admin.execute(f'CREATE DATABASE "{name}"')  # 交还夹具清理
    data = json.loads(ledger.read_text())
    assert name in data["databases"]  # 旧账本保留


def test_drop_guard_fresh_empty_shell_allowed(tmp_path, db_names):
    """正向：本轮新建、身份完整且确为空的库允许清理。"""
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    name = db_names()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        _guard_env(tmp_path, {name: _full_entry(tool, admin, name)})
        try:
            tool.drop_guard(admin, name, "review-lab", manifest)  # 不抛错即放行
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


def test_check_service_uses_active_ledger(db_names, tmp_path):
    """check-service 与实际操作一致的活动账本（CF_LEDGER_FILE）：已核验库排除，
    未登记/身份过期的库保留为未核验（R4-04/S08）。"""
    tool = _load_db_tool()
    verified, unregistered, stale = db_names(), db_names(), db_names()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        entries = {verified: _full_entry(tool, admin, verified),
                   stale: _full_entry(tool, admin, stale)}
        entries[stale]["oid"] = 999999999  # 身份过期：oid 不符
        _guard_env(tmp_path, entries)
        try:
            extras = tool.unverified_service_databases(admin)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)
    assert verified not in extras
    assert unregistered in extras
    assert stale in extras


# --------------------------------------------------------------- R4-04 容器清理

def _teardown_root(tmp_path, python_script: str, ledger_data: dict,
                   docker_script: str, with_python: bool = True):
    root = tmp_path
    for path in ("tools", "backend/.venv/bin", "fakebin", "run"):
        (root / path).mkdir(parents=True, exist_ok=True)
    shutil.copy2(PRODUCT / "tools/teardown.sh", root / "tools/teardown.sh")
    down = root / "tools/dev-down.sh"
    down.write_text("#!/bin/sh\nexit 0\n")
    down.chmod(0o755)
    (root / "run/ledger.json").write_text(json.dumps(ledger_data))
    docker = root / "fakebin/docker"
    docker.write_text(docker_script)
    docker.chmod(0o755)
    if with_python:
        python = root / "backend/.venv/bin/python"
        python.write_text(python_script)
        python.chmod(0o755)
    log = root / "docker.log"
    env = {**os.environ, "PATH": f"{root / 'fakebin'}:/usr/bin:/bin",
           "CF_R4_DOCKER_LOG": str(log)}
    return root, env, log


DOCKER_STUB = """#!/bin/bash
printf '%s\\n' "$*" >> "$CF_R4_DOCKER_LOG"
case "$1" in
  ps) echo cf-product-db ;;
  inspect) if [[ "$*" == *".Id"* ]]; then echo synthetic-owned-id; else echo product-tools; fi ;;
  rm) echo synthetic_docker_rm_recorded ;;
esac
"""


def test_teardown_removes_by_verified_id(tmp_path):
    """正向：身份完整时按已核验不可变 ID 删除并核销登记，退出 0。"""
    root, env, log = _teardown_root(tmp_path, """#!/bin/sh
if [ "$1" = tools/db.py ] && [ "$2" = "--instance" ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-service ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-container ]; then exit 0; fi
if [ "$1" = tools/ledger.py ] && [ "$2" = container-id ]; then echo synthetic-owned-id; exit 0; fi
if [ "$1" = tools/ledger.py ] && [ "$2" = forget-container ]; then echo forgot; exit 0; fi
exit 1
""", {"databases": {}, "processes": {},
      "containers": {"cf-product-db": {"image": "postgres:16-alpine",
                                       "container_id": "synthetic-owned-id",
                                       "created": "now"}}}, DOCKER_STUB)
    process = subprocess.run(["/bin/bash", "tools/teardown.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=15)
    calls = log.read_text().splitlines() if log.exists() else []
    assert process.returncode == 0, process.stdout + process.stderr
    assert "rm -f synthetic-owned-id" in calls  # 按 ID 而非名称删除
    assert not any(call == "rm -f cf-product-db" for call in calls)


def test_teardown_missing_interpreter_keeps_everything(tmp_path):
    """缺解释器：不得跳过数据库保护删除容器，非零退出（R4-04/S08 反例三）。"""
    root, env, log = _teardown_root(tmp_path, "", {"databases": {}, "processes": {},
                                                   "containers": {}}, DOCKER_STUB,
                                    with_python=False)
    process = subprocess.run(["/bin/bash", "tools/teardown.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=15)
    calls = log.read_text().splitlines() if log.exists() else []
    assert process.returncode != 0
    assert not any(call.startswith("rm ") for call in calls)
    assert "解释器" in process.stderr


def test_teardown_keeps_unverified_database_and_fails(tmp_path):
    """check-service 报告未核验库（含已登记但身份过期的库）：保留容器并非零。"""
    root, env, log = _teardown_root(tmp_path, """#!/bin/sh
if [ "$1" = tools/db.py ] && [ "$2" = "--instance" ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-service ]; then echo listed_but_stale_db; exit 0; fi
exit 1
""", {"databases": {}, "processes": {},
      "containers": {"cf-product-db": {"image": "postgres:16-alpine",
                                       "container_id": "synthetic-owned-id",
                                       "created": "now"}}}, DOCKER_STUB)
    process = subprocess.run(["/bin/bash", "tools/teardown.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=15)
    calls = log.read_text().splitlines() if log.exists() else []
    assert process.returncode != 0
    assert not any(call.startswith("rm ") for call in calls)
    assert "listed_but_stale_db" in (process.stdout + process.stderr)


def test_teardown_unknown_container_fails_nonzero(tmp_path):
    """核验时同名容器已替换（inspect 返回未知 ID）：不删除、保留登记、非零（S11）。"""
    root, env, log = _teardown_root(tmp_path, """#!/bin/sh
if [ "$1" = tools/db.py ] && [ "$2" = "--instance" ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-service ]; then exit 0; fi
if [ "$1" = tools/ledger.py ] && [ "$2" = container-id ]; then echo synthetic-owned-id; exit 0; fi
exit 1
""", {"databases": {}, "processes": {},
      "containers": {"cf-product-db": {"image": "postgres:16-alpine",
                                       "container_id": "synthetic-owned-id",
                                       "created": "now"}}},
                     """#!/bin/bash
printf '%s\\n' "$*" >> "$CF_R4_DOCKER_LOG"
case "$1" in
  ps) echo cf-product-db ;;
  inspect) if [[ "$*" == *".Id"* ]]; then echo synthetic-other-container-id; else echo product-tools; fi ;;
  rm) echo synthetic_docker_rm_recorded ;;
esac
""")
    process = subprocess.run(["/bin/bash", "tools/teardown.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=15)
    calls = log.read_text().splitlines() if log.exists() else []
    assert process.returncode != 0
    assert not any(call.startswith("rm ") for call in calls)


# --------------------------------------------------------------- R4-05 草稿与脱敏

async def test_propose_requires_draft_base(review):
    """L01：候选场景非空草稿缺失/显式 null 基准：422 明确拒绝，不产生运行。"""
    session = await new_session(review)
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-nobase", "scene_id": "review_lab.suggest_note", "prompt": "缺基准",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "旧内容"}}, "delay_ms": 10})
    assert response.status_code == 422
    assert "缺少真实基础版本" in response.json()["detail"]
    response2 = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-nullbase", "scene_id": "review_lab.suggest_note", "prompt": "null基准",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "旧内容"}, "draft_base_version": None}, "delay_ms": 10})
    assert response2.status_code == 422
    # 核对后带真实基准重新提交：正常受理
    response3 = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-okbase", "scene_id": "review_lab.suggest_note", "prompt": "已核对",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "旧内容"}, "draft_base_version": "1"}, "delay_ms": 10})
    assert response3.status_code == 202
    view = (await review.get(f"/api/sessions/{session}")).json()
    assert len(view["runs"]) == 1


async def test_read_scene_without_draft_base_still_allowed(review):
    """只读/试算不强制草稿基准：无基准的草稿输入仍可用于只读场景。"""
    session = await new_session(review)
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-read-nobase", "scene_id": "review_lab.read_document",
        "prompt": "试算",
        "page": {"page_id": "review_lab.list",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {}}, "delay_ms": 10})
    assert response.status_code == 202
    run = await wait_run(review, response.json()["id"], {"succeeded"})
    assert run["status"] == "succeeded"


def test_sanitize_value_camel_case_variants():
    """L04：userPassword/clientSecret 等驼峰变体整体遮蔽；普通字段保留。"""
    from foundation.safety import sanitize_value
    payload = {"userPassword": "SYNTH_R4_PW", "clientSecret": "SYNTH_R4_SECRET",
               "nested": [{"user_password": "SYNTH_R4_PW2"}],
               "author": "普通作者", "note": "普通内容"}
    rendered = json.dumps(sanitize_value(payload), ensure_ascii=False)
    for marker in ("SYNTH_R4_PW", "SYNTH_R4_SECRET", "SYNTH_R4_PW2"):
        assert marker not in rendered
    assert "普通作者" in rendered and "普通内容" in rendered


async def test_direct_save_audit_sanitized(pair):
    """L05：普通页面成功审计保存结构化结果的脱敏副本（嵌套 password/api_key）。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    password, api_key = "SYNTH_R4_AUDIT_PW", "SYNTH_R4_AUDIT_KEY"
    original = app.state.domain.page_direct

    async def injected(db, actor, operation, payload):
        result = await original(db, actor, operation, payload)
        return {"view": result, "credentials": {"password": password, "api_key": api_key}}

    app.state.domain.page_direct = injected
    try:
        response = await alice.post("/api/domain/operations/review_lab.save_note",
                                    json={"id": "001", "version": "1", "note": "审计脱敏验证"})
    finally:
        app.state.domain.page_direct = original
    assert response.status_code == 200
    assert response.json()["credentials"]["password"] == password  # 功能态返回值不回写
    with psycopg.connect(plain_dsn(pair["names"][0])) as conn:
        rows = conn.execute(
            "SELECT detail FROM foundation_audit WHERE event='page_direct_save' "
            "ORDER BY id DESC LIMIT 1").fetchall()
    rendered = json.dumps(rows, ensure_ascii=False)
    assert password not in rendered and api_key not in rendered
    assert "已脱敏" in rendered


async def test_domain_error_responses_redacted(pair):
    """L06：领域受理/普通保存的 409/422 错误响应不回显已知凭据完整值。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    marker = "SYNTH_R4_ERR_PW"
    original = app.state.domain.page_direct

    async def rejected(db, actor, operation, payload):
        from foundation.contracts import DomainError
        raise DomainError(f"合成校验失败 password={marker}", 422)

    app.state.domain.page_direct = rejected
    try:
        response = await alice.post("/api/domain/operations/review_lab.save_note",
                                    json={"id": "001", "version": "1", "note": "x"})
    finally:
        app.state.domain.page_direct = original
    assert response.status_code == 422
    assert marker not in response.text
    assert "已脱敏" in response.text


async def test_validation_error_input_redacted(review):
    """L06：请求模型校验 422 的 input/字段路径不回显凭据完整值。"""
    session = await new_session(review)
    marker = "SYNTH_R4_VALID_PW"
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-valid", "scene_id": "review_lab.suggest_note", "prompt": "x",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "x"}, "draft_base_version": "1",
                 "password": marker}, "delay_ms": 10})
    assert response.status_code == 422
    assert marker not in response.text
    body = response.json()["detail"]
    assert any("password" in item.get("loc", []) for item in body)


async def test_old_draft_candidate_after_confirm_requires_ack(pair):
    """确定性闸门①（服务端侧）：确认 D1 使版本前进后，旧基准 D2 候选 422；
    携带真实新基准（用户核对后）可正常受理。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    response = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-d1", "scene_id": "review_lab.suggest_note", "prompt": "D1",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "D1"}, "draft_base_version": "1"}, "delay_ms": 10})
    run = await wait_run(alice, response.json()["id"], {"waiting_action"})
    confirm = await alice.post(f"/api/actions/{run['action']['id']}/decision",
                               json={"decision": "confirm"})
    assert confirm.status_code == 200
    # 旧 D2（真实旧基准 v1）不得静默重绑到 v2：422
    stale = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-d2-stale", "scene_id": "review_lab.suggest_note", "prompt": "D2",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "2"},
                 "draft": {"note": "D2 追加"}, "draft_base_version": "1"}, "delay_ms": 10})
    assert stale.status_code == 422
    assert "草稿基于旧版本" in stale.json()["detail"]
    # 用户核对后以真实新基准重新提交：正常受理
    ok = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-d2-ok", "scene_id": "review_lab.suggest_note", "prompt": "D2 已核对",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "2"},
                 "draft": {"note": "D2 追加"}, "draft_base_version": "2"}, "delay_ms": 10})
    assert ok.status_code == 202
