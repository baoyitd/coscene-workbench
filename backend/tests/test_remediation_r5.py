"""第五轮整改回归（R5-01 至 R5-06）：Unicode 标识符事务原子性、初始化证明
结构完整性、对象识别（下划线类型/分区表/无关序列）、服务与容器对应、
连接保护（无 FORCE）、大写敏感字段脱敏。

围绕机制补正反回归，不只对复验样例打补丁；全部使用随机临时库、伪命令与
合成标记，负向删库只调用保护逻辑，不执行真实 DROP。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from conftest import ADMIN_DSN, INSTANCES, USERS, dsn, login, new_session, sync_dsn, wait_run
from sqlalchemy import text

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
    spec = importlib.util.spec_from_file_location("cf_r5_db_tool_test", PRODUCT / "tools/db.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _review_manifest(tool):
    (_cfg, root), _ = INSTANCES
    return tool.read_manifest(root)


def _guard_env(tmp_path, entries: dict):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"databases": entries, "processes": {}, "containers": {}}))
    os.environ["CF_LEDGER_FILE"] = str(ledger)


def _full_entry(tool, admin, name, instance="review-lab"):
    oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()[0]
    return {"instance": instance, "admin": tool.admin_locator(), "oid": oid,
            "system_id": tool.system_identifier(admin)}


# --------------------------------------------------------------- R5-01 Unicode 标识符

R5_REJECT_FORMS = [
    "SELECT 1 AS 中文$tag$; COMMIT; -- $tag$",      # Unicode 标识符内 $tag$ 藏 COMMIT
    "SELECT 1 AS 中文$tag$; ROLLBACK; -- $tag$",    # 同形藏 ROLLBACK（不得虚假成功）
    "SELECT 1 AS åÉ序$tag$; COMMIT",                # 其他非 ASCII 标识符字符
]

R5_ALLOW_FORMS = [
    "SELECT 1 AS 中文$tag$",                         # 合法 Unicode 标识符
    "SELECT $tag$; COMMIT inside dollar $tag$; SELECT 2",  # 合法 dollar 字符串
]


@pytest.mark.parametrize("statement", R5_REJECT_FORMS)
def test_unicode_identifier_rejects_tx_control(statement):
    from foundation.actions import DomainCommitNotAllowed, reject_tx_control_sql
    with pytest.raises(DomainCommitNotAllowed):
        reject_tx_control_sql(text(statement))


@pytest.mark.parametrize("statement", R5_ALLOW_FORMS)
def test_unicode_identifier_benign_allowed(statement):
    from foundation.actions import reject_tx_control_sql
    reject_tx_control_sql(text(statement))


@pytest.mark.parametrize("keyword", ["COMMIT", "ROLLBACK"])
async def test_unicode_identifier_atomicity_integration(pair, keyword):
    """Unicode 标识符隐藏 COMMIT/ROLLBACK 两面：执行前拒绝；业务、动作、回执、
    运行、审计与成功消息全部一致（不得部分提交，不得虚假成功）。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    response = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": f"r5-{keyword.lower()}", "scene_id": "review_lab.suggest_note",
        "prompt": "原子性",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "Unicode 验证"}, "draft_base_version": "1"},
        "delay_ms": 10})
    run = await wait_run(alice, response.json()["id"], {"waiting_action"})
    action_id = run["action"]["id"]
    original = app.state.domain.apply

    async def attempt(tx, actor, operation, target, payload):
        result = await original(tx, actor, operation, target, payload)
        await tx.execute(text(f"SELECT 1 AS 中文$tag$; {keyword}; -- $tag$"))
        if keyword == "COMMIT":
            raise RuntimeError("合成的领域后续异常")
        return result  # ROLLBACK 面：领域正常返回也不得制造成功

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
    run_state = (await alice.get(f"/api/runs/{run['id']}")).json()
    assert run_state["status"] == "waiting_action"
    with psycopg.connect(plain_dsn(pair["names"][0])) as conn:
        events = [row[0] for row in conn.execute(
            "SELECT event FROM foundation_audit WHERE action_id=%s", (action_id,)).fetchall()]
    assert "committed" not in events
    messages = (await alice.get(f"/api/sessions/{session}")).json()["messages"]
    assert not any("正式数据已写入" in m["content"] for m in messages)
    retry = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert retry.status_code == 200


# --------------------------------------------------------------- R5-02 初始化证明

async def test_stamp_only_missing_core_structure_refused(instances, db_names):
    """伪 stamp + 空绑定表 + 缺核心表：服务与 CLI 均零写入拒绝（R5-02）。"""
    (_cfg, review_root), _ = instances
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE TABLE cf_foundation_alembic_version "
                     "(version_num varchar(32) PRIMARY KEY)")
        conn.execute("INSERT INTO cf_foundation_alembic_version VALUES ('p0001')")
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text)")
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(_cfg, review_root, name)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
           "CF_DB_URL_REVIEW_LAB": dsn(name)}
    proc = subprocess.run([sys.executable, "tools/db.py", "--instance", "review-lab",
                           "migrate"], cwd=PRODUCT, env=env, capture_output=True, text=True)
    assert proc.returncode != 0
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT to_regclass('public.foundation_runs')"
                            ).fetchone()[0] is None  # 核心表不得被补齐后认领
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0


async def test_foreign_sequence_after_migration_refused(instances, db_names):
    """真实公共迁移残留 + 来源未知序列：拒绝认领并零写入；清除外来序列后
    的残留仍来源不明（R6 起不自动恢复），拒绝并保留。"""
    from foundation.migrator import run_migrations
    (_cfg, review_root), _ = instances
    name = db_names()
    run_migrations(dsn(name), PRODUCT / "backend/foundation/migrations",
                   "cf_foundation_alembic_version")
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE SEQUENCE public.foreign_seq START 73")
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        assert conn.execute("SELECT last_value FROM public.foreign_seq").fetchone() == (73,)
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0
        conn.execute("DROP SEQUENCE public.foreign_seq")
    # 外来对象清除后的中断残留仍无归属证明：R6 起不自动恢复，保留并拒绝
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0
        assert conn.execute("SELECT to_regclass('public.foundation_runs')"
                            ).fetchone()[0] is not None


# --------------------------------------------------------------- R5-03 对象识别

@pytest.mark.parametrize("kind", ["underscore_enum", "partitioned_table"])
async def test_underscore_type_and_partitioned_table_detected(instances, db_names, kind):
    """下划线开头的用户类型 / 无子表的分区表：初始化和空壳判断都不得漏检。"""
    (_cfg, review_root), _ = instances
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        if kind == "underscore_enum":
            conn.execute("CREATE TYPE public._synthetic_state AS ENUM ('new', 'old')")
        else:
            conn.execute("CREATE TABLE public.p_seq (id integer, note text) "
                         "PARTITION BY RANGE (id)")
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT to_regclass('public.foundation_instance_binding')"
                            ).fetchone()[0] is None
        if kind == "partitioned_table":
            assert conn.execute("SELECT relname FROM pg_class WHERE relkind='p'"
                                ).fetchone() is not None


@pytest.mark.parametrize("kind", ["underscore_enum", "partitioned_table"])
def test_drop_guard_rejects_underscore_type_and_partition(tmp_path, db_names, kind):
    """无绑定库仅有下划线类型 / 分区表：删库 guard 必须拒绝（负向只调保护逻辑）。"""
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    name = db_names()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin, \
            psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        if kind == "underscore_enum":
            conn.execute("CREATE TYPE public._synthetic_state AS ENUM ('new', 'old')")
        else:
            conn.execute("CREATE TABLE public.p_seq (id integer, note text) "
                         "PARTITION BY RANGE (id)")
        _guard_env(tmp_path, {name: _full_entry(tool, admin, name)})
        try:
            with pytest.raises(SystemExit, match="没有有效绑定"):
                tool.drop_guard(admin, name, "review-lab", manifest)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


# --------------------------------------------------------------- R5-04 服务与容器对应

def test_check_service_requires_instance_and_binding_state(tmp_path, db_names):
    """check-service 核验实例字段与绑定/对象状态：缺实例字段的登记不算已处理。"""
    tool = _load_db_tool()
    manifests = tool._load_manifests()
    missing_instance, bound = db_names(), db_names()
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    with psycopg.connect(plain_dsn(bound), autocommit=True) as conn:
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text, package_id text,"
                     " package_version text, contract text)")
        conn.execute("INSERT INTO foundation_instance_binding VALUES (1, %s, %s, %s, %s)",
                     ("review-lab", manifest.id, manifest.version, tool.CONTRACT))
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        missing = _full_entry(tool, admin, missing_instance)
        missing.pop("instance")  # 旧账本缺实例字段
        entry_bound = _full_entry(tool, admin, bound)
        _guard_env(tmp_path, {missing_instance: missing, bound: entry_bound})
        try:
            extras = tool.unverified_service_databases(admin)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)
    assert missing_instance in extras   # 缺实例字段：不算已安全处理
    assert bound not in extras          # 完整登记 + 完整绑定：已安全处理


def test_check_container_correspondence_rules(tmp_path):
    """容器登记须含服务定位与标识且与现场一致；缺字段的旧账本拒绝。"""
    tool = _load_db_tool()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        # 缺服务身份的旧账本：拒绝
        ledger = tmp_path / "ledger.json"
        ledger.write_text(json.dumps({"databases": {}, "processes": {},
                                      "containers": {"cf-product-db": {
                                          "image": "postgres:16-alpine",
                                          "container_id": "synthetic-id", "created": "old"}}}))
        os.environ["CF_LEDGER_FILE"] = str(ledger)
        try:
            with pytest.raises(SystemExit, match="缺少服务身份"):
                tool.check_container_correspondence(admin, "cf-product-db")
            # 补记一致的服务身份后放行并返回登记 ID
            os.system(f"{sys.executable} {PRODUCT / 'tools/ledger.py'} record-service "
                      f"cf-product-db {tool.admin_locator()} {tool.system_identifier(admin)}")
            assert tool.check_container_correspondence(admin, "cf-product-db") == "synthetic-id"
            # 服务标识不符（模拟所查服务被替换）：拒绝
            os.system(f"{sys.executable} {PRODUCT / 'tools/ledger.py'} record-service "
                      f"cf-product-db {tool.admin_locator()} 99999999999999999999")
            with pytest.raises(SystemExit, match="服务标识"):
                tool.check_container_correspondence(admin, "cf-product-db")
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


def test_teardown_fails_when_container_correspondence_unproven(tmp_path):
    """check-container 失败（所查服务与容器不对应）：不删容器并非零退出。"""
    import shutil
    root = tmp_path
    for path in ("tools", "backend/.venv/bin", "fakebin", "run"):
        (root / path).mkdir(parents=True, exist_ok=True)
    shutil.copy2(PRODUCT / "tools/teardown.sh", root / "tools/teardown.sh")
    down = root / "tools/dev-down.sh"
    down.write_text("#!/bin/sh\nexit 0\n")
    down.chmod(0o755)
    (root / "run/ledger.json").write_text(json.dumps({"databases": {}, "processes": {},
                                                      "containers": {}}))
    python = root / "backend/.venv/bin/python"
    python.write_text("""#!/bin/sh
if [ "$1" = tools/db.py ] && [ "$2" = "--instance" ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-service ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-container ]; then echo synthetic_mismatch >&2; exit 1; fi
exit 1
""")
    python.chmod(0o755)
    docker = root / "fakebin/docker"
    docker.write_text("""#!/bin/bash
printf '%s\\n' "$*" >> "$CF_R5_DOCKER_LOG"
case "$1" in
  ps) echo cf-product-db ;;
  inspect) if [[ "$*" == *".Id"* ]]; then echo synthetic-owned-id; else echo product-tools; fi ;;
  rm) echo synthetic_docker_rm_recorded ;;
esac
""")
    docker.chmod(0o755)
    log = root / "docker.log"
    env = {**os.environ, "PATH": f"{root / 'fakebin'}:/usr/bin:/bin",
           "CF_R5_DOCKER_LOG": str(log)}
    process = subprocess.run(["/bin/bash", "tools/teardown.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=15)
    calls = log.read_text().splitlines() if log.exists() else []
    assert process.returncode != 0
    assert not any(call.startswith("rm ") for call in calls)


def test_teardown_positive_path_still_works(tmp_path):
    """正向：check-service 干净、check-container 通过、ID 一致时按 ID 删除并核销。"""
    import shutil
    root = tmp_path
    for path in ("tools", "backend/.venv/bin", "fakebin", "run"):
        (root / path).mkdir(parents=True, exist_ok=True)
    shutil.copy2(PRODUCT / "tools/teardown.sh", root / "tools/teardown.sh")
    down = root / "tools/dev-down.sh"
    down.write_text("#!/bin/sh\nexit 0\n")
    down.chmod(0o755)
    (root / "run/ledger.json").write_text(json.dumps({"databases": {}, "processes": {},
                                                      "containers": {}}))
    python = root / "backend/.venv/bin/python"
    python.write_text("""#!/bin/sh
if [ "$1" = tools/db.py ] && [ "$2" = "--instance" ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-service ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-container ]; then exit 0; fi
if [ "$1" = tools/ledger.py ] && [ "$2" = container-id ]; then echo synthetic-owned-id; exit 0; fi
if [ "$1" = tools/ledger.py ] && [ "$2" = forget-container ]; then exit 0; fi
exit 1
""")
    python.chmod(0o755)
    docker = root / "fakebin/docker"
    docker.write_text("""#!/bin/bash
printf '%s\\n' "$*" >> "$CF_R5_DOCKER_LOG"
case "$1" in
  ps) echo cf-product-db ;;
  inspect) if [[ "$*" == *".Id"* ]]; then echo synthetic-owned-id; else echo product-tools; fi ;;
  rm) echo synthetic_docker_rm_recorded ;;
esac
""")
    docker.chmod(0o755)
    log = root / "docker.log"
    env = {**os.environ, "PATH": f"{root / 'fakebin'}:/usr/bin:/bin",
           "CF_R5_DOCKER_LOG": str(log)}
    process = subprocess.run(["/bin/bash", "tools/teardown.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=15)
    calls = log.read_text().splitlines() if log.exists() else []
    assert process.returncode == 0, process.stdout + process.stderr
    assert "rm -f synthetic-owned-id" in calls


# --------------------------------------------------------------- R5-05 连接保护

def test_drop_guard_rejects_unverified_connections(tmp_path, db_names):
    """完整登记的空库上存在另一客户端连接：guard 拒绝；连接断开且库为空后放行。

    负向只调用保护逻辑，不断开模拟客户端，不实际删库。
    """
    tool = _load_db_tool()
    manifest = _review_manifest(tool)
    name = db_names()
    other = psycopg.connect(plain_dsn(name), autocommit=True)
    try:
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            _guard_env(tmp_path, {name: _full_entry(tool, admin, name)})
            try:
                with pytest.raises(SystemExit, match="未核验的客户端连接"):
                    tool.drop_guard(admin, name, "review-lab", manifest)
                # 模拟客户端仍可正常使用（guard 未触碰它）
                assert other.execute("SELECT 1").fetchone() == (1,)
            finally:
                os.environ.pop("CF_LEDGER_FILE", None)
    finally:
        other.close()
    # 连接关闭后：完整身份的空库仍可按受控流程清理
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        _guard_env(tmp_path, {name: _full_entry(tool, admin, name)})
        try:
            tool.drop_guard(admin, name, "review-lab", manifest)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


def test_drop_command_does_not_use_force():
    """产品删除路径不使用 FORCE：新接入连接由 PostgreSQL 连接锁拒绝 DROP。"""
    source = (PRODUCT / "tools/db.py").read_text()
    assert "WITH (FORCE)" not in source


# --------------------------------------------------------------- R5-06 大写敏感字段

def test_sanitize_value_uppercase_variants():
    """USERPASSWORD/CLIENTSECRET 等大写变体整体遮蔽；普通字段保留。"""
    from foundation.safety import sanitize_value
    payload = {"USERPASSWORD": "SYN_R5_UP_PW", "CLIENTSECRET": "SYN_R5_UP_SECRET",
               "userPassword": "SYN_R5_LOW_PW", "api_key": "SYN_R5_KEY",
               "author": "普通作者", "nested": [{"TOKEN": "SYN_R5_TOKEN"}]}
    rendered = json.dumps(sanitize_value(payload), ensure_ascii=False)
    for marker in ("SYN_R5_UP_PW", "SYN_R5_UP_SECRET", "SYN_R5_LOW_PW",
                   "SYN_R5_KEY", "SYN_R5_TOKEN"):
        assert marker not in rendered
    assert "普通作者" in rendered


async def test_uppercase_secrets_masked_in_steps_and_audit(pair):
    """步骤输入与失败审计副本：大写敏感键不可见；对照键与普通字段照常。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    password, secret = "SYN_R5_STEP_PW", "SYN_R5_STEP_SECRET"
    original_run = app.state.domain.run

    async def domain_run(_scene_id, ctx):
        await ctx.call_tool("review_lab.check_compliance",
                            {"USERPASSWORD": password, "CLIENTSECRET": secret,
                             "note": "违禁"})
        return ctx.propose(operation="review_lab.save_note",
                           payload={"note": "不应到达"}, display="不应到达",
                           target=ctx.object_ref)

    app.state.domain.run = domain_run
    try:
        response = await alice.post(f"/api/sessions/{session}/turns", json={
            "request_id": "r5-upper", "scene_id": "review_lab.suggest_note",
            "prompt": "failed",
            "page": {"page_id": "review_lab.document",
                     "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                     "draft": {"note": "x"}, "draft_base_version": "1"}, "delay_ms": 10})
        failed = await wait_run(alice, response.json()["id"], {"failed"})
    finally:
        app.state.domain.run = original_run
    steps = json.dumps(failed["steps"], ensure_ascii=False)
    assert password not in steps and secret not in steps
    with psycopg.connect(plain_dsn(pair["names"][0])) as conn:
        audit = conn.execute(
            "SELECT detail FROM foundation_audit WHERE run_id=%s AND event='run_failed'",
            (failed["id"],)).fetchall()
    rendered = json.dumps(audit, ensure_ascii=False)
    assert password not in rendered and secret not in rendered
    assert "已脱敏" in rendered


async def test_uppercase_validation_input_masked(review):
    """422 校验响应中 page.USERPASSWORD 的 input 不回显完整值。"""
    session = await new_session(review)
    marker = "SYN_R5_VALID_PW"
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r5-valid", "scene_id": "review_lab.suggest_note", "prompt": "x",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "x"}, "draft_base_version": "1",
                 "USERPASSWORD": marker}, "delay_ms": 10})
    assert response.status_code == 422
    assert marker not in response.text
