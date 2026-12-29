"""第三轮整改回归（R3-01 至 R3-05）：SQL 词法边界、未绑定库识别、
资源身份核验、草稿基准契约、结构化敏感字段留痕。
正反两面覆盖机制，不只对复验样例打补丁；全部使用随机临时库/伪命令。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from conftest import ADMIN_DSN, INSTANCES, USERS, dsn, login, new_session, sync_dsn, wait_run
from sqlalchemy import text

PRODUCT = Path(__file__).resolve().parents[2]


def plain_dsn(name: str) -> str:
    # CF-WO-003：由 conftest 的服务基址派生（支持 CF_DB_ADMIN_URL 重定向）
    return sync_dsn(name)


# --------------------------------------------------------------- R3-01 SQL 词法边界

REJECT_FORMS = [
    "SELECT '--ordinary-string'; COMMIT",                    # 复验样例：字符串内含 --
    "SELECT 'it''s -- tricky'; ROLLBACK",                    # 转义引号 + 注释形态 + 回滚
    "SELECT $$dollar quoted; not a boundary$$; COMMIT",      # dollar 字符串后的真实多语句
    'SELECT "ident--ifier"; BEGIN',                          # 引号标识符内含注释形态
    "/* block */ SELECT 1; -- tail\nCOMMIT",                 # 混合注释 + 多语句
    "WITH x AS (SELECT '--a') SELECT * FROM x; ABORT",       # CTE + ABORT
]

ALLOW_FORMS = [
    "SELECT '--ordinary-string'",                            # 字符串内含 -- 只是内容
    "SELECT $$COMMIT$$",                                     # dollar 字符串内的 COMMIT 是内容
    'SELECT "weird;ident" FROM t',                           # 引号标识符内的分号是内容
    "SELECT 1; SELECT 2; SELECT 3",                          # 多条数据语句
    "WITH x AS (SELECT 1) UPDATE t SET a = 1 FROM x",        # CTE 写
    "EXPLAIN SELECT 1",                                      # 只读分析
]


@pytest.mark.parametrize("statement", REJECT_FORMS)
def test_sql_lexer_rejects_tx_control_forms(statement):
    from foundation.actions import reject_tx_control_sql, DomainCommitNotAllowed
    with pytest.raises(DomainCommitNotAllowed):
        reject_tx_control_sql(text(statement))


@pytest.mark.parametrize("statement", ALLOW_FORMS)
def test_sql_lexer_allows_data_statements(statement):
    from foundation.actions import reject_tx_control_sql
    reject_tx_control_sql(text(statement))  # 不抛错即放行


async def test_quoted_comment_commit_integration(pair):
    """集成路径：先写业务再执行字符串含 -- 的组合 SQL 并抛错——
    业务未提交、动作 pending、无部分成功留痕。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    response = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r3-sql", "scene_id": "review_lab.suggest_note", "prompt": "原子性",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "原子性验证"}, "draft_base_version": "1"}, "delay_ms": 10})
    run = await wait_run(alice, response.json()["id"], {"waiting_action"})
    action_id = run["action"]["id"]
    original = app.state.domain.apply

    async def attempt(tx, actor, operation, target, payload):
        await original(tx, actor, operation, target, payload)
        await tx.execute(text("SELECT '--ordinary-string'; COMMIT"))
        raise RuntimeError("合成的领域后续异常")

    app.state.domain.apply = attempt
    try:
        before = (await alice.get("/api/business/documents/001")).json()
        response = await alice.post(f"/api/actions/{action_id}/decision",
                                    json={"decision": "confirm"})
    finally:
        app.state.domain.apply = original
    assert response.status_code == 503
    after = (await alice.get("/api/business/documents/001")).json()
    assert after == before
    action = (await alice.get(f"/api/actions/{action_id}")).json()
    assert action["status"] == "pending" and action["receipt"] is None
    with psycopg.connect(plain_dsn(pair["names"][0])) as conn:
        events = [row[0] for row in conn.execute(
            "SELECT event FROM foundation_audit WHERE action_id=%s", (action_id,)).fetchall()]
    assert "committed" not in events
    # 违约后动作仍可正常重试确认（契约路径不受影响）
    retry = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert retry.status_code == 200


# --------------------------------------------------------------- R3-02 未绑定库识别

async def _boot(cfg, root, name):
    from foundation.instance import create_instance_app
    app = create_instance_app(cfg, root, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        pass


@pytest.mark.parametrize("kind", ["schema_table", "public_view", "matview", "foreign_sequence"])
async def test_unbound_nonpublic_objects_refused(instances, db_names, kind):
    """未绑定库内已有其他 schema 表、public 视图/物化视图/序列：拒绝接管且零写入。"""
    (review_cfg, review_root), _ = instances
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        if kind == "schema_table":
            conn.execute("CREATE SCHEMA legacy_business")
            conn.execute("CREATE TABLE legacy_business.records (id integer, note text)")
            conn.execute("INSERT INTO legacy_business.records VALUES (1, 'sentinel')")
            check_sql = "SELECT note FROM legacy_business.records WHERE id=1"
        elif kind == "public_view":
            conn.execute("CREATE VIEW public.legacy_business_view AS SELECT 42 AS id")
            check_sql = "SELECT id FROM public.legacy_business_view"
        elif kind == "matview":
            conn.execute("CREATE MATERIALIZED VIEW public.legacy_mv AS SELECT 7 AS id")
            check_sql = "SELECT id FROM public.legacy_mv"
        else:
            conn.execute("CREATE SEQUENCE public.legacy_seq START 100")
            check_sql = "SELECT last_value FROM public.legacy_seq"
    with pytest.raises(RuntimeError, match="未登记实例绑定"):
        await _boot(review_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT to_regclass('public.foundation_instance_binding')"
                            ).fetchone()[0] is None
        assert conn.execute(check_sql).fetchone() is not None
        assert conn.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()[0] == 0


async def test_foundation_styled_without_proof_refused(instances, db_names):
    """貌似底座命名的对象但无迁移版本记录：不构成接管证明，拒绝并保留。"""
    (review_cfg, review_root), _ = instances
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE TABLE foundation_fake_object (id integer PRIMARY KEY)")
        conn.execute("CREATE TABLE foundation_instance_binding (singleton integer PRIMARY KEY)")
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(review_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT to_regclass('public.foundation_fake_object')"
                            ).fetchone()[0] is not None
        binding_row = conn.execute("SELECT count(*) FROM foundation_instance_binding"
                                   ).fetchone()[0]
    assert binding_row == 0  # 未被强行写入绑定


async def test_interrupted_init_residue_not_adopted(instances, db_names):
    """中断初始化残留（版本记录存在但无绑定）：R6 起不自动恢复，拒绝并保留。"""
    from foundation.migrator import run_migrations

    (review_cfg, review_root), _ = instances
    name = db_names()
    run_migrations(dsn(name), PRODUCT / "backend/foundation/migrations",
                   "cf_foundation_alembic_version")
    # 中断残留来源不明：不凭空表名/版本标记认领，零写入并提示人工核对
    with pytest.raises(RuntimeError, match="无法验证来源"):
        await _boot(review_cfg, review_root, name)
    with psycopg.connect(plain_dsn(name)) as conn:
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0
        assert conn.execute("SELECT to_regclass('public.foundation_runs')"
                            ).fetchone()[0] is not None


# --------------------------------------------------------------- R3-03 清理身份核验

def _load_db_tool(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("cf_r3_db_tool_test", PRODUCT / "tools/db.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _guard_env(tmp_path, entry: dict):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"databases": entry, "processes": {}, "containers": {}}))
    os.environ["CF_LEDGER_FILE"] = str(ledger)


def test_drop_guard_empty_binding_with_business_refused(tmp_path, db_names):
    """空绑定表 + 其他业务表：即使身份字段齐全也必须拒绝（绑定记录为空不算有效）。"""
    tool = _load_db_tool(tmp_path)
    name = db_names()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin, \
            psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text)")
        conn.execute("CREATE TABLE legacy_business_record (id integer PRIMARY KEY, note text)")
        conn.execute("INSERT INTO legacy_business_record VALUES (1, 'sentinel')")
        oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()[0]
        _guard_env(tmp_path, {name: {"instance": "review-lab", "admin": tool.admin_locator(),
                                     "oid": oid, "system_id": tool.system_identifier(admin)}})
        try:
            with pytest.raises(SystemExit, match="没有有效绑定"):
                tool.drop_guard(admin, name, "review-lab")
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)
        assert conn.execute("SELECT note FROM legacy_business_record WHERE id=1").fetchone() == (
            "sentinel",)


def test_drop_guard_full_identity_own_database_allowed(tmp_path, db_names, instances):
    """正向：完整身份 + 本实例完整绑定（实例/包/版本/契约）+ 业务数据的库允许清理。

    只调用保护函数与最终核对，不实际删除；验证放行条件后由夹具删库。
    """
    tool = _load_db_tool(tmp_path)
    (review_cfg, review_root), _ = instances
    manifest = tool.read_manifest(review_root)
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn:
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text, package_id text,"
                     " package_version text, contract text)")
        conn.execute("INSERT INTO foundation_instance_binding VALUES (1, %s, %s, %s, %s)",
                     ("review-lab", manifest.id, manifest.version, tool.CONTRACT))
        conn.execute("CREATE TABLE business_record (id integer PRIMARY KEY)")
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()[0]
        _guard_env(tmp_path, {name: {"instance": "review-lab", "admin": tool.admin_locator(),
                                     "oid": oid, "system_id": tool.system_identifier(admin)}})
        try:
            tool.drop_guard(admin, name, "review-lab", manifest)  # 不抛错即放行
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


def test_drop_guard_rejects_wrong_instance_binding(tmp_path, db_names, instances):
    """库内绑定属于其他实例（或包/契约不一致）：拒绝。"""
    tool = _load_db_tool(tmp_path)
    (review_cfg, review_root), _ = instances
    manifest = tool.read_manifest(review_root)
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn, \
            psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text, package_id text,"
                     " package_version text, contract text)")
        conn.execute("INSERT INTO foundation_instance_binding VALUES (1, %s, %s, %s, %s)",
                     ("pricing-lab", manifest.id, manifest.version, tool.CONTRACT))
        oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()[0]
        _guard_env(tmp_path, {name: {"instance": "review-lab", "admin": tool.admin_locator(),
                                     "oid": oid, "system_id": tool.system_identifier(admin)}})
        try:
            with pytest.raises(SystemExit, match="pricing-lab"):
                tool.drop_guard(admin, name, "review-lab", manifest)
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


@pytest.mark.parametrize("field,bad", [("oid", "999999999"), ("system_id", "7000000000000000000")])
def test_drop_guard_rejects_replaced_service_or_database(tmp_path, db_names, field, bad):
    """同地址同 oid 也可能是替换后的服务：oid/服务标识不一致即拒绝。"""
    tool = _load_db_tool(tmp_path)
    name = db_names()
    with psycopg.connect(plain_dsn(name), autocommit=True) as conn, \
            psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        conn.execute("CREATE TABLE foundation_instance_binding "
                     "(singleton integer PRIMARY KEY, instance_id text)")
        conn.execute("INSERT INTO foundation_instance_binding VALUES (1, 'review-lab')")
        oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()[0]
        entry = {"instance": "review-lab", "admin": tool.admin_locator(),
                 "oid": oid, "system_id": tool.system_identifier(admin)}
        entry[field] = int(bad) if field == "oid" else bad
        _guard_env(tmp_path, {name: entry})
        try:
            with pytest.raises(SystemExit, match="不一致"):
                tool.drop_guard(admin, name, "review-lab")
        finally:
            os.environ.pop("CF_LEDGER_FILE", None)


def test_teardown_stops_container_removal_when_db_refused(tmp_path):
    """删库被拒时不得继续删除承载容器，且 teardown 以非零退出。"""
    root = tmp_path
    for path in ("tools", "backend/.venv/bin", "fakebin"):
        (root / path).mkdir(parents=True)
    (root / "tools/teardown.sh").write_text((PRODUCT / "tools/teardown.sh").read_text())
    down = root / "tools/dev-down.sh"
    down.write_text("#!/bin/sh\nexit 0\n")
    down.chmod(0o755)
    python = root / "backend/.venv/bin/python"
    python.write_text("""#!/bin/sh
if [ "$1" = tools/db.py ] && [ "$2" = "--instance" ]; then echo synthetic_database_drop_refused >&2; exit 1; fi
exit 1
""")
    python.chmod(0o755)
    docker = root / "fakebin/docker"
    docker.write_text("""#!/bin/bash
printf '%s\\n' "$*" >> "$CF_R3_DOCKER_LOG"
case "$1" in
  ps) echo cf-product-db ;;
  inspect) if [[ "$*" == *".Id"* ]]; then echo synthetic-owned-id; else echo product-tools; fi ;;
  rm) echo synthetic_docker_rm_recorded ;;
esac
""")
    docker.chmod(0o755)
    log = root / "docker.log"
    env = {**os.environ, "PATH": f"{root / 'fakebin'}:/usr/bin:/bin",
           "CF_R3_DOCKER_LOG": str(log)}
    process = subprocess.run(["/bin/bash", "tools/teardown.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=15)
    calls = log.read_text().splitlines() if log.exists() else []
    assert "rm -f cf-product-db" not in calls
    assert process.returncode != 0


def test_teardown_keeps_container_with_unverified_databases(tmp_path):
    """容器内还有其他未核验数据库：不得关停共享数据库服务。"""
    root = tmp_path
    for path in ("tools", "backend/.venv/bin", "fakebin", "run"):
        (root / path).mkdir(parents=True)
    (root / "tools/teardown.sh").write_text((PRODUCT / "tools/teardown.sh").read_text())
    down = root / "tools/dev-down.sh"
    down.write_text("#!/bin/sh\nexit 0\n")
    down.chmod(0o755)
    (root / "run/ledger.json").write_text(json.dumps(
        {"databases": {}, "processes": {},
         "containers": {"cf-product-db": {"image": "postgres:16-alpine",
                                          "container_id": "synthetic-owned-id",
                                          "created": "now"}}}))
    python = root / "backend/.venv/bin/python"
    # db.py drop 成功（无登记库可删）；check-service 返回一个未核验库
    python.write_text("""#!/bin/sh
if [ "$1" = tools/db.py ] && [ "$2" = "--instance" ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-service ]; then echo other_project_db; exit 0; fi
exit 1
""")
    python.chmod(0o755)
    docker = root / "fakebin/docker"
    docker.write_text("""#!/bin/bash
printf '%s\\n' "$*" >> "$CF_R3_DOCKER_LOG"
case "$1" in
  ps) echo cf-product-db ;;
  inspect) if [[ "$*" == *".Id"* ]]; then echo synthetic-owned-id; else echo product-tools; fi ;;
  rm) echo synthetic_docker_rm_recorded ;;
esac
""")
    docker.chmod(0o755)
    log = root / "docker.log"
    env = {**os.environ, "PATH": f"{root / 'fakebin'}:/usr/bin:/bin",
           "CF_R3_DOCKER_LOG": str(log)}
    process = subprocess.run(["/bin/bash", "tools/teardown.sh"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=15)
    calls = log.read_text().splitlines() if log.exists() else []
    assert "rm -f cf-product-db" not in calls
    assert process.returncode != 0
    assert "other_project_db" in (process.stdout + process.stderr)


# --------------------------------------------------------------- R3-04 草稿基准契约

async def test_propose_with_stale_draft_base_rejected(review):
    """候选场景携带与当前版本不一致的草稿基础版本：422 明确拒绝，不产生运行。"""
    session = await new_session(review)
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r3-stale-base", "scene_id": "review_lab.suggest_note", "prompt": "旧草稿",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "旧草稿"}, "draft_base_version": "9"},
        "delay_ms": 10})
    assert response.status_code == 422
    assert "草稿基于旧版本" in response.json()["detail"]
    view = (await review.get(f"/api/sessions/{session}")).json()
    assert view["runs"] == []


async def test_read_scene_ignores_draft_base(review):
    """只读/试算不强制：带旧基础版本的草稿仍可只读（保留真实基准）。"""
    session = await new_session(review)
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r3-read-base", "scene_id": "review_lab.read_document", "prompt": "只读",
        "page": {"page_id": "review_lab.list",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {}, "draft_base_version": "9"},
        "delay_ms": 10})
    assert response.status_code == 202
    run = await wait_run(review, response.json()["id"], {"succeeded"})
    assert run["status"] == "succeeded"


async def test_propose_with_matching_draft_base_accepted(review):
    """基础版本与当前一致：正常受理（与既有契约兼容）。"""
    session = await new_session(review)
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r3-ok-base", "scene_id": "review_lab.suggest_note", "prompt": "正常草稿",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "正常"}, "draft_base_version": "1"},
        "delay_ms": 10})
    assert response.status_code == 202
    run = await wait_run(review, response.json()["id"], {"waiting_action"})
    assert run["action"]["target"]["version"] == "1"


# --------------------------------------------------------------- R3-05 结构化敏感字段

def test_sanitize_value_masks_sensitive_keys():
    """已知密码/令牌字段（含嵌套与大小写/分隔符变化）整体遮蔽；普通字段保留。"""
    from foundation.safety import sanitize_value

    marker, key_marker, token_marker = "SYNTH_PW", "SYNTH_KEY", "SYNTH_TOKEN"
    payload = {
        "note": "普通内容",
        "password": marker,
        "Password": marker,
        "credentials": {"api_key": key_marker, "nested": [{"access_token": token_marker}]},
        "items": [{"secret": marker}, {"plain": "ok"}],
        "author": "不应误伤的普通字段",
    }
    rendered = json.dumps(sanitize_value(payload), ensure_ascii=False)
    for sensitive in (marker, key_marker, token_marker):
        assert sensitive not in rendered
    assert "已脱敏" in rendered and "普通内容" in rendered and "不应误伤的普通字段" in rendered


async def test_structured_secrets_masked_in_steps_and_audit(pair):
    """步骤输入/输出与失败审计：password、嵌套 api_key、输出 access_token 均不可见。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    password, api_key, output_token = "SYNTH_R3_PW", "SYNTH_R3_KEY", "SYNTH_R3_TOKEN"
    domain = app.state.domain
    original_run, original_tool = domain.run, domain.check_compliance

    async def tool(_db, _actor, payload):
        if payload["case"] == "failed":
            raise RuntimeError("合成的工具失败")
        return {"access_token": output_token, "note": "可见诊断"}

    async def domain_run(_scene_id, ctx):
        await ctx.call_tool("review_lab.check_compliance", {
            "case": ctx.prompt, "password": password,
            "credentials": {"api_key": api_key}})
        return ctx.propose(operation="review_lab.save_note",
                           payload={"note": "合成候选"}, display="合成候选",
                           target=ctx.object_ref)

    domain.run, domain.check_compliance = domain_run, tool
    try:
        response = await alice.post(f"/api/sessions/{session}/turns", json={
            "request_id": "r3-secret-fail", "scene_id": "review_lab.suggest_note",
            "prompt": "failed",
            "page": {"page_id": "review_lab.document",
                     "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                     "draft": {"note": "x"}, "draft_base_version": "1"}, "delay_ms": 10})
        failed = await wait_run(alice, response.json()["id"], {"failed"})
        response2 = await alice.post(f"/api/sessions/{session}/turns", json={
            "request_id": "r3-secret-ok", "scene_id": "review_lab.suggest_note",
            "prompt": "succeeded",
            "page": {"page_id": "review_lab.document",
                     "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                     "draft": {"note": "x"}, "draft_base_version": "1"}, "delay_ms": 10})
        success = await wait_run(alice, response2.json()["id"], {"waiting_action"})
    finally:
        domain.run, domain.check_compliance = original_run, original_tool
    failed_steps = json.dumps(failed["steps"], ensure_ascii=False)
    success_steps = json.dumps(success["steps"], ensure_ascii=False)
    for leaked in (password, api_key):
        assert leaked not in failed_steps
    assert output_token not in success_steps and "可见诊断" in success_steps
    with psycopg.connect(plain_dsn(pair["names"][0])) as conn:
        audit = conn.execute(
            "SELECT detail FROM foundation_audit WHERE run_id=%s AND event='run_failed'",
            (failed["id"],)).fetchall()
    rendered_audit = json.dumps(audit, ensure_ascii=False)
    assert password not in rendered_audit and api_key not in rendered_audit
