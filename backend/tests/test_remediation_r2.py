"""第二轮整改回归（R2-01 至 R2-05、O01）：注释形态事务控制、绑定初始化竞争、
资源身份核验、错误信息结构化脱敏、相同决定并发回放。全部使用真实
PostgreSQL 随机临时库或伪命令/隔离副本，不触碰既有资源。
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
import pytest
from conftest import (ADMIN_DSN, INSTANCES, USERS, client_for, dsn, login,
                      new_session, sync_dsn, wait_run)
from sqlalchemy import text

PRODUCT = Path(__file__).resolve().parents[2]


async def propose_note(client, request_id: str, note: str):
    session = await new_session(client)
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "review_lab.suggest_note", "prompt": note,
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": note}, "draft_base_version": "1"}, "delay_ms": 10})
    assert response.status_code == 202, response.text
    return session, response.json()["id"]


async def formal_note(client, object_id: str = "001") -> dict:
    return (await client.get(f"/api/business/documents/{object_id}")).json()


def audit_events(db_name: str, action_id: str | None = None, run_id: str | None = None) -> list:
    with psycopg.connect(sync_dsn(db_name)) as conn:
        if action_id:
            return conn.execute("SELECT event, detail FROM foundation_audit WHERE action_id=%s "
                                "ORDER BY id", (action_id,)).fetchall()
        return conn.execute("SELECT event, detail FROM foundation_audit WHERE run_id=%s "
                            "ORDER BY id", (run_id,)).fetchall()


# --------------------------------------------------------------- R2-01 注释形态事务控制

COMMENTED = [
    "-- synthetic line comment\nCOMMIT",
    "/* synthetic block comment */ COMMIT",
    "/* multi\nline\ncomment */\nROLLBACK",
    "SELECT 1; -- tail\nCOMMIT",
]


@pytest.mark.parametrize("statement", COMMENTED)
async def test_commented_tx_control_sql_blocked(pair, statement):
    """带行/块注释、多语句形式的事务控制 SQL 同样被拒绝：
    接口失败、业务未生效、动作 pending 并留痕。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run_id = await propose_note(alice, f"r201-{len(statement)}", "注释事务控制")
    run = await wait_run(alice, run_id, {"waiting_action"})
    action_id = run["action"]["id"]
    original = app.state.domain.apply

    async def breached(db, actor, operation, target, payload):
        receipt = await original(db, actor, operation, target, payload)
        await db.execute(text(statement))
        return receipt

    app.state.domain.apply = breached
    try:
        before = await formal_note(alice)
        response = await alice.post(f"/api/actions/{action_id}/decision",
                                    json={"decision": "confirm"})
    finally:
        app.state.domain.apply = original
    assert response.status_code == 503, response.text
    assert await formal_note(alice) == before
    action = (await alice.get(f"/api/actions/{action_id}")).json()
    assert action["status"] == "pending" and action["decision"] is None


async def test_benign_raw_sql_still_allowed(pair):
    """正常合法读写不受限制：领域在受控事务内执行普通 SELECT 仍可确认成功。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run_id = await propose_note(alice, "r201-benign", "合法原始查询")
    run = await wait_run(alice, run_id, {"waiting_action"})
    original = app.state.domain.apply

    async def with_benign_sql(db, actor, operation, target, payload):
        await db.execute(text("SELECT 1"))
        return await original(db, actor, operation, target, payload)

    app.state.domain.apply = with_benign_sql
    try:
        response = await alice.post(f"/api/actions/{run['action']['id']}/decision",
                                    json={"decision": "confirm"})
    finally:
        app.state.domain.apply = original
    assert response.status_code == 200 and response.json()["status"] == "committed"


# --------------------------------------------------------------- R2-02 绑定与迁移安全初始化

async def test_unbound_nonempty_database_refused(instances, db_names):
    """未绑定且已有非底座对象的库：拒绝接管，原对象与数据不变。"""
    from foundation.instance import create_instance_app

    (review_cfg, review_root), _ = instances
    name = db_names()
    with psycopg.connect(dsn(name).replace("+psycopg", ""), autocommit=True) as conn:
        conn.execute("CREATE TABLE external_existing_records (id integer PRIMARY KEY, value text)")
        conn.execute("INSERT INTO external_existing_records VALUES (1, 'synthetic sentinel')")
    before = set(psycopg.connect(dsn(name).replace("+psycopg", "")).execute(
        "SELECT tablename FROM pg_tables WHERE schemaname='public'"))
    app = create_instance_app(review_cfg, review_root, dsn(name), synthetic_users=USERS)
    with pytest.raises(RuntimeError, match="未登记实例绑定"):
        async with app.router.lifespan_context(app):
            pass
    with psycopg.connect(dsn(name).replace("+psycopg", "")) as conn:
        after = {row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'")}
        sentinel = conn.execute("SELECT value FROM external_existing_records WHERE id=1").fetchone()
    assert after == {row[0] for row in before}
    assert sentinel == ("synthetic sentinel",)


async def test_unbound_foundation_only_database_not_adopted(instances, db_names):
    """只含底座样式表的无绑定残留：R6 起不自动恢复/认领，保留并拒绝、零写入。

    完整形状与空数据都不构成归属证明；确属本轮创建的临时库按资源保护约定
    人工处理后重试，不在产品内自动恢复。
    """
    from foundation.instance import create_instance_app
    from foundation.migrator import run_migrations

    (review_cfg, review_root), _ = instances
    name = db_names()
    run_migrations(dsn(name), PRODUCT / "backend/foundation/migrations",
                   "cf_foundation_alembic_version")  # 模拟公共迁移后中断的不完整初始化
    app = create_instance_app(review_cfg, review_root, dsn(name), synthetic_users=USERS)
    with pytest.raises(RuntimeError, match="无法验证来源"):
        async with app.router.lifespan_context(app):
            pass
    with psycopg.connect(dsn(name).replace("+psycopg", "")) as conn:
        assert conn.execute("SELECT count(*) FROM foundation_instance_binding"
                            ).fetchone()[0] == 0  # 未被强行写入绑定
        assert conn.execute("SELECT to_regclass('public.foundation_runs')"
                            ).fetchone()[0] is not None  # 原残留保留


async def test_cli_migrate_registers_binding_and_blocks_second(instances, db_names):
    """CLI 迁移在空库登记唯一绑定；第二实例对同一库的 CLI 迁移被拒绝且无写入。"""
    name = db_names()
    key_review = "CF_DB_URL_REVIEW_LAB"
    key_pricing = "CF_DB_URL_PRICING_LAB"
    # 子进程必须使用本轮测试指定的隔离服务；不能回退到默认开发端口。
    env_base = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
                "CF_DB_ADMIN_URL": ADMIN_DSN}
    first = subprocess.run([sys.executable, "tools/db.py", "--instance", "review-lab", "migrate"],
                           cwd=PRODUCT, env={**env_base, key_review: dsn(name)},
                           capture_output=True, text=True)
    assert first.returncode == 0, first.stdout + first.stderr
    with psycopg.connect(dsn(name).replace("+psycopg", "")) as conn:
        binding = conn.execute("SELECT instance_id FROM foundation_instance_binding").fetchone()
        before = {row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'")}
    assert binding == ("review-lab",)
    second = subprocess.run([sys.executable, "tools/db.py", "--instance", "pricing-lab", "migrate"],
                            cwd=PRODUCT, env={**env_base, key_pricing: dsn(name)},
                            capture_output=True, text=True)
    assert second.returncode != 0
    with psycopg.connect(dsn(name).replace("+psycopg", "")) as conn:
        after = {row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'")}
    assert after == before and "pricing_lab_quotes" not in after


async def test_concurrent_bootstrap_single_winner(instances, db_names):
    """两个实例并发争用同一空库：只有一个完成登记与领域迁移，另一个在写入前拒绝。"""
    from foundation.instance import create_instance_app

    (review_cfg, review_root), (pricing_cfg, pricing_root) = instances
    name = db_names()
    apps = [create_instance_app(cfg, root, dsn(name), synthetic_users=USERS)
            for cfg, root in ((review_cfg, review_root), (pricing_cfg, pricing_root))]

    async def boot(app):
        try:
            async with app.router.lifespan_context(app):
                pass
            return "started"
        except RuntimeError:
            return "rejected"

    results = await asyncio.gather(*(boot(app) for app in apps))
    assert sorted(results) == ["rejected", "started"], results
    with psycopg.connect(dsn(name).replace("+psycopg", "")) as conn:
        tables = {row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'")}
        binding_count = conn.execute("SELECT count(*) FROM foundation_instance_binding").fetchone()[0]
    assert binding_count == 1
    # 败者在领域迁移前被拒绝：两套领域表不能同时出现
    assert not ({"review_lab_documents", "pricing_lab_quotes"} <= tables)


# --------------------------------------------------------------- R2-03 资源身份核验

def _load_ledger_module(tmp_path):
    spec = importlib.util.spec_from_file_location("cf_ledger_test", PRODUCT / "tools/ledger.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.LEDGER = tmp_path / "ledger.json"
    return module


def test_pid_reuse_detected_by_start_identity(tmp_path):
    """同一 PID、同一命令、不同启动时间：核验必须拒绝（macOS 双空格格式）。"""
    module = _load_ledger_module(tmp_path)
    cmd = "/synthetic/python -m foundation.server --instance review-lab --port 15201"
    first = SimpleNamespace(returncode=0, stdout=f"Sun Dec  6 10:00:00 2026  {cmd}\n")
    reused = SimpleNamespace(returncode=0, stdout=f"Sun Dec  6 11:30:00 2026  {cmd}\n")
    with patch.object(module.subprocess, "run", side_effect=[first, reused]):
        with contextlib.redirect_stdout(io.StringIO()):
            module.record_process("review-lab", 4242, "foundation.server --instance review-lab")
            recorded = module.load()["processes"]["review-lab"]["lstart"]
            verification = module.verify_process("review-lab")
    assert recorded == "Sun Dec 6 10:00:00 2026"  # 完整启动时间而非 "Sun Dec"
    assert verification == 3


def test_pid_verified_when_identity_matches(tmp_path):
    """启动身份与命令一致：核验通过并返回 pid。"""
    module = _load_ledger_module(tmp_path)
    cmd = "/synthetic/python -m foundation.server --instance review-lab --port 15201"
    line = f"Sun Dec  6 10:00:00 2026  {cmd}\n"
    probe = SimpleNamespace(returncode=0, stdout=line)
    with patch.object(module.subprocess, "run", side_effect=[probe, probe]):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            module.record_process("review-lab", 4242, "foundation.server --instance review-lab")
            assert module.verify_process("review-lab") == 0
    assert "4242" in out.getvalue()


DOCKER_STUB = """#!/usr/bin/env python3
import json, os, sys
args=sys.argv[1:]
with open(os.environ["CF_R2_CALL_LOG"], "a") as output:
    output.write(json.dumps(args) + "\\n")
if args and args[0] == "ps":
    print("cf-product-db")
elif args and args[0] == "inspect":
    print("synthetic-new-container-id" if ".Id" in " ".join(args) else "product-tools")
"""


def test_teardown_keeps_replaced_container(tmp_path):
    """账本登记旧容器，当前同名容器已被替换（不可变 ID 不同）：不得删除，
    登记保留且 teardown 非零退出（R4-04/S09/S11）。"""
    import os
    import shutil

    root = tmp_path
    tools = root / "tools"
    run = root / "run"
    fakebin = root / "fakebin"
    venvbin = root / "backend/.venv/bin"
    for directory in (tools, run, fakebin, venvbin):
        directory.mkdir(parents=True)
    for name in ("dev-down.sh", "teardown.sh", "ledger.py"):
        shutil.copy2(PRODUCT / "tools" / name, tools / name)
    (run / "ledger.json").write_text(json.dumps({
        "databases": {}, "processes": {},
        "containers": {"cf-product-db": {"image": "postgres:16-alpine",
                                         "container_id": "synthetic-old-container-id",
                                         "created": "old"}}}))
    python = venvbin / "python"
    python.write_text("""#!/bin/sh
if [ "$1" = tools/db.py ] && [ "$2" = "--instance" ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-service ]; then exit 0; fi
if [ "$1" = tools/db.py ] && [ "$2" = check-container ]; then exit 0; fi
if [ "$1" = tools/ledger.py ] && [ "$2" = container-id ]; then echo synthetic-old-container-id; exit 0; fi
exit 1
""")
    python.chmod(0o755)
    docker = fakebin / "docker"
    docker.write_text(DOCKER_STUB)
    docker.chmod(0o755)
    fake_sleep = fakebin / "sleep"
    fake_sleep.write_text("#!/bin/sh\nexit 0\n")
    fake_sleep.chmod(0o755)
    log = root / "docker-calls.jsonl"
    env = {**os.environ, "PATH": f"{fakebin}:{os.environ['PATH']}", "CF_R2_CALL_LOG": str(log)}
    proc = subprocess.run(["bash", str(tools / "teardown.sh")], cwd=root, env=env,
                          capture_output=True, text=True)
    assert proc.returncode != 0, proc.stdout + proc.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(call[:1] == ["rm"] for call in calls)
    assert any(call[:1] == ["inspect"] and ".Id" in " ".join(call) for call in calls)


def test_db_drop_identity_checks(tmp_path):
    """db.py drop：未登记拒绝；登记+oid 一致可删；同名替换（oid 变化）拒绝。"""
    import os
    from uuid import uuid4

    ledger_file = tmp_path / "ledger.json"
    env = {**os.environ, "CF_LEDGER_FILE": str(ledger_file), "PATH": os.environ["PATH"]}
    name = "cf_product_r203_" + uuid4().hex[:12]

    def cli(*args):
        return subprocess.run([sys.executable, "tools/db.py", *args], cwd=PRODUCT, env=env,
                              capture_output=True, text=True)

    try:
        # 未登记：拒绝删除
        refused = cli("--instance", "review-lab", "--database", name, "drop")
        assert refused.returncode != 0 and "拒绝删除" in (refused.stdout + refused.stderr)
        # 创建并登记（oid 入账）
        created = cli("--instance", "review-lab", "--database", name, "create")
        assert created.returncode == 0, created.stdout + created.stderr
        entry = json.loads(ledger_file.read_text())["databases"][name]
        assert entry["oid"] > 0
        # 同名替换：手动删库重建 → oid 变化 → 拒绝删除
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
            admin.execute(f'CREATE DATABASE "{name}"')
        replaced = cli("--instance", "review-lab", "--database", name, "drop")
        assert replaced.returncode != 0 and "oid" in (replaced.stdout + replaced.stderr)
        # 恢复身份后允许删除（adopt 重新登记当前 oid）
        adopted = cli("--instance", "review-lab", "--database", name, "adopt")
        assert adopted.returncode == 0
        dropped = cli("--instance", "review-lab", "--database", name, "drop")
        assert dropped.returncode == 0, dropped.stdout + dropped.stderr
    finally:
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


# --------------------------------------------------------------- R2-05 结构化错误脱敏

async def test_step_payload_redacted_in_steps_and_audit(pair):
    """步骤 input/output 与审计嵌套载荷：已知凭据标记不可原样出现，且有脱敏标记。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    canary = "SYNTHETIC_R2_STEP_MARKER"
    session, run_id = await propose_note(alice, "r205-steps", f"违禁词 password={canary}")
    run = await wait_run(alice, run_id, {"failed"})
    rendered_steps = json.dumps(run["steps"], ensure_ascii=False)
    assert canary not in rendered_steps and "已脱敏" in rendered_steps
    rows = audit_events(pair["names"][0], run_id=run_id)
    rendered_audit = json.dumps([row[1] for row in rows], ensure_ascii=False)
    assert canary not in rendered_audit
    assert any(row[0] == "run_failed" for row in rows)


@pytest.mark.parametrize("status", [409, 422])
async def test_decision_domain_error_response_redacted(pair, status):
    """领域 409/422 业务异常的接口响应不含凭据标记；审计保持脱敏。"""
    from foundation.contracts import DomainError

    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run_id = await propose_note(alice, f"r205-{status}", "确认失败安全验证")
    run = await wait_run(alice, run_id, {"waiting_action"})
    action_id = run["action"]["id"]
    canary = f"SYNTHETIC_R2_ACTION_{status}_MARKER"
    original = app.state.domain.apply

    async def failing_apply(*_args):
        raise DomainError(f"专业校验失败 password={canary}", status)

    app.state.domain.apply = failing_apply
    try:
        response = await alice.post(f"/api/actions/{action_id}/decision",
                                    json={"decision": "confirm"})
    finally:
        app.state.domain.apply = original
    assert response.status_code == 409
    assert canary not in response.text and "已脱敏" in response.text
    rows = audit_events(pair["names"][0], action_id=action_id)
    rendered = json.dumps([row[1] for row in rows], ensure_ascii=False)
    assert canary not in rendered


def test_quoted_password_with_spaces_redacted():
    """已知 password 字段的引号值含空格时整体遮蔽。"""
    from foundation.safety import safe_error_text

    marker = "SYNTHETIC_R2_QUOTED_MARKER"
    for sample in (f'password="first {marker} last"',
                   f"password=' spaced {marker} value '",
                   f'passwd="bare-{marker}"'):
        rendered = safe_error_text(sample)
        assert marker not in rendered and "已脱敏" in rendered, (sample, rendered)


# --------------------------------------------------------------- O01 相同决定并发回放

async def test_same_decision_late_failure_replays_receipt(pair):
    """首个确认暂时校验失败、失败落账前第二个相同确认成功：
    前者按权威终态收到既有回执（可清楚识别已保存），权威状态 committed。"""
    from foundation.contracts import DomainError

    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run_id = await propose_note(alice, "r2-o01", "同决定并发验证")
    run = await wait_run(alice, run_id, {"waiting_action"})
    action_id = run["action"]["id"]
    original_apply, original_outcome = app.state.domain.apply, app.state.gate._outcome
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def first_fails_then_succeeds(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise DomainError("合成的临时校验失败", 422)
        return await original_apply(*args)

    async def hold_failure(action, actor, status, event, detail, on_finalize):
        if event == "validation_failed":
            entered.set()
            await release.wait()
        return await original_outcome(action, actor, status, event, detail, on_finalize)

    app.state.domain.apply = first_fails_then_succeeds
    app.state.gate._outcome = hold_failure
    first = asyncio.create_task(alice.post(f"/api/actions/{action_id}/decision",
                                           json={"decision": "confirm"}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        second = await alice.post(f"/api/actions/{action_id}/decision",
                                  json={"decision": "confirm"})
        release.set()
        earlier = await asyncio.wait_for(first, timeout=10)
    finally:
        release.set()
        app.state.domain.apply = original_apply
        app.state.gate._outcome = original_outcome
        if not first.done():
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
    assert second.status_code == 200
    action = (await alice.get(f"/api/actions/{action_id}")).json()
    assert action["status"] == "committed" and action["decision"] == "confirm"
    assert earlier.status_code == 200 and earlier.json()["receipt"] == action["receipt"]
    # 业务只写入一次
    saved = await formal_note(alice)
    assert saved["note"] == "[审阅建议] 同决定并发验证" and saved["version"] == "2"
