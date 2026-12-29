"""第一轮整改回归（F01–F04、F08）：候选目标绑定、受控事务、并发终态、
错绑迁移前置校验、错误脱敏与截断标记。全部使用真实 PostgreSQL 随机临时库。
"""

from __future__ import annotations

import asyncio

import psycopg
import pytest
from conftest import INSTANCES, client_for, dsn, login, new_session, sync_dsn, wait_run
from sqlalchemy import text


async def propose_note(client, request_id: str, note: str, version: str = "1",
                       session: str | None = None, hold: bool = False):
    session = session or await new_session(client)
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "review_lab.suggest_note", "prompt": note,
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": version},
                 "draft": {"note": note}, "draft_base_version": version}, "delay_ms": 10, "hold_result": hold})
    assert response.status_code == 202, response.text
    return session, response.json()["id"]


async def formal_note(client, object_id: str = "001") -> dict:
    return (await client.get(f"/api/business/documents/{object_id}")).json()


# --------------------------------------------------------------- F01 原对象与版本绑定

async def test_stale_after_acceptance_confirms_fail_without_overwrite(pair):
    """受理后对象被人工更新：候选固定受理版本，确认按原版本明确失败，人工内容不变。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    before = await formal_note(alice)
    session, run_id = await propose_note(alice, "f01-stale", "受理后的旧草稿", hold=True)
    manual = await alice.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": before["version"],
                                    "note": "人工后来的修改"})
    assert manual.status_code == 200
    await alice.post(f"/api/test/runs/{run_id}/release")
    run = await wait_run(alice, run_id, {"waiting_action"})
    # 候选目标固定为受理时的版本（不是人工保存后的新版本）
    assert run["action"]["target"] == {"type": "review_lab.document", "id": "001",
                                       "version": before["version"]}
    confirm = await alice.post(f"/api/actions/{run['action']['id']}/decision",
                               json={"decision": "confirm"})
    assert confirm.status_code == 409
    action = (await alice.get(f"/api/actions/{run['action']['id']}")).json()
    assert action["status"] == "stale" and action["decision"] is None
    after = await formal_note(alice)
    assert after["note"] == "人工后来的修改" and after["version"] == manual.json()["version"]
    assert (await alice.get(f"/api/runs/{run_id}")).json()["status"] == "stale"


async def test_wrong_target_rejected_without_action(pair):
    """领域误返回同类型另一对象：公共层拒绝生成可误写的动作，另一对象不变。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    original = app.state.domain.run
    before_one, before_two = await formal_note(alice), await formal_note(alice, "002")

    async def wrong_target(scene_id, ctx):
        result = await original(scene_id, ctx)
        if result.get("kind") == "proposal":
            result["target"] = {**result["target"], "id": "002",
                                "version": before_two["version"]}
        return result

    app.state.domain.run = wrong_target
    try:
        _, run_id = await propose_note(alice, "f01-target", "候选目标错配验证")
        run = await wait_run(alice, run_id, {"failed"})
    finally:
        app.state.domain.run = original
    assert run["action"] is None
    assert "不一致" in (run["error"] or "")
    assert await formal_note(alice, "002") == before_two
    assert await formal_note(alice) == before_one


async def test_pricing_stale_candidate_fails_without_overwrite(pair):
    """报价领域同样按受理版本约束：确认时版本已变则明确过期，折扣不变。"""
    pricing = pair["clients"][1]
    await login(pricing, "alice")
    session = await new_session(pricing)
    response = await pricing.post(f"/api/sessions/{session}/turns", json={
        "request_id": "f01-pricing", "scene_id": "pricing_lab.suggest_discount",
        "prompt": "报价旧候选", "delay_ms": 10,
        "page": {"page_id": "pricing_lab.quote",
                 "object": {"type": "pricing_lab.quote", "id": "Q101", "version": "1"},
                 "draft": {"discount": 20}, "draft_base_version": "1"}})
    assert response.status_code == 202, response.text
    run = await wait_run(pricing, response.json()["id"], {"waiting_action"})
    assert run["action"]["target"]["version"] == "1"
    reviewed = await pricing.post("/api/domain/operations/pricing_lab.mark_reviewed",
                                  json={"id": "Q101", "version": "1"})
    assert reviewed.status_code == 200
    confirm = await pricing.post(f"/api/actions/{run['action']['id']}/decision",
                                 json={"decision": "confirm"})
    assert confirm.status_code == 409
    quote = (await pricing.get("/api/business/quotes/Q101")).json()
    assert quote["discount"] == 10 and quote["version"] == "2"


# --------------------------------------------------------------- F02 受控事务封死提交路径

async def _make_pending(alice, request_id: str):
    session, run_id = await propose_note(alice, request_id, "受控事务验证")
    run = await wait_run(alice, run_id, {"waiting_action"})
    return run["action"]["id"]


@pytest.mark.parametrize("breach", ["session_commit", "session_rollback",
                                    "connection", "run_sync", "raw_sql"])
async def test_controlled_tx_commit_paths_blocked(pair, breach):
    """领域经公开受控接口的任何常规提交/回滚路径都被拒绝：
    接口失败、业务未生效、动作保持 pending 并留痕。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    action_id = await _make_pending(alice, f"f02-{breach}")
    original = app.state.domain.apply

    async def breached(db, actor, operation, target, payload):
        receipt = await original(db, actor, operation, target, payload)
        if breach == "session_commit":
            await db.commit()
        elif breach == "session_rollback":
            await db.rollback()
        elif breach == "connection":
            connection = await db.connection()
            await connection.commit()
        elif breach == "run_sync":
            await db.run_sync(lambda sync_session: sync_session.commit())
        elif breach == "raw_sql":
            await db.execute(text("COMMIT"))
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
    assert (await alice.get(f"/api/runs/{action['run_id']}")).json()["status"] == "waiting_action"
    # 违反受控事务契约有留痕
    with psycopg.connect(sync_dsn(pair["names"][0])) as conn:
        events = [row[0] for row in conn.execute(
            "SELECT event FROM foundation_audit WHERE action_id=%s", (action_id,)).fetchall()]
    assert "infra_failed" in events
    # 违约后仍可正常重试确认（动作保持 pending，契约路径仍可用）
    retry = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert retry.status_code == 200 and retry.json()["status"] == "committed"


# --------------------------------------------------------------- F03 并发失败不覆盖终态

async def _race_failure_then_reject(pair, request_id: str, kind: str):
    """确定性屏障复现：失败处理暂停期间另一请求完成拒绝；终态必须保持 rejected。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    before = await formal_note(alice)
    action_id = await _make_pending(alice, request_id)
    if kind == "stale":
        direct = await alice.post("/api/domain/operations/review_lab.save_note",
                                  json={"id": "001", "version": before["version"],
                                        "note": "使候选过期的人工保存"})
        assert direct.status_code == 200
    else:
        original = app.state.domain.apply

        async def invalid(db, actor, operation, target, payload):
            from foundation.contracts import DomainError
            raise DomainError("模拟领域校验拒绝")

        app.state.domain.apply = invalid
    gate = app.state.gate
    original_outcome = gate._outcome
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause_outcome(action_id_arg, actor, status, event, detail, on_finalize):
        if event == kind:
            entered.set()
            await release.wait()
        return await original_outcome(action_id_arg, actor, status, event, detail, on_finalize)

    gate._outcome = pause_outcome
    task = asyncio.create_task(alice.post(f"/api/actions/{action_id}/decision",
                                          json={"decision": "confirm"}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        reject = await alice.post(f"/api/actions/{action_id}/decision",
                                  json={"decision": "reject"})
        release.set()
        confirm = await asyncio.wait_for(task, timeout=10)
    finally:
        release.set()
        gate._outcome = original_outcome
        if kind != "stale":
            app.state.domain.apply = original
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    return alice, action_id, reject, confirm


@pytest.mark.parametrize("kind", ["stale", "validation_failed"])
async def test_failure_does_not_override_rejected(pair, kind):
    """过期/校验失败处理与拒绝交错：已拒绝的权威状态、决定与运行状态不被改写；
    之后的相同决定重放、相反决定冲突均按真实最终状态。"""
    alice, action_id, reject, confirm = await _race_failure_then_reject(
        pair, f"f03-{kind}", kind)
    assert reject.status_code == 200
    assert confirm.status_code == 409
    action = (await alice.get(f"/api/actions/{action_id}")).json()
    assert action["status"] == "rejected" and action["decision"] == "reject"
    run = (await alice.get(f"/api/runs/{action['run_id']}")).json()
    assert run["status"] == "rejected"
    # 迟到失败有留痕但权威状态未被改写
    with psycopg.connect(sync_dsn(pair["names"][0])) as conn:
        events = [row[0] for row in conn.execute(
            "SELECT event FROM foundation_audit WHERE action_id=%s", (action_id,)).fetchall()]
        stored = conn.execute(
            "SELECT status, decision FROM foundation_actions WHERE id=%s",
            (action_id,)).fetchone()
    assert stored == ("rejected", "reject")
    assert "late_failure_ignored" in events
    # 相同决定（reject）可重放；相反决定（confirm）按真实终态冲突
    replay = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "reject"})
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    flip = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert flip.status_code == 409


# --------------------------------------------------------------- F04 绑定先于迁移

async def test_wrong_binding_rejected_before_any_write(instances, db_names):
    """把报价实例指向已绑定审阅实例的库：拒绝且该库没有任何新增表/记录变化。"""
    from foundation.instance import create_instance_app

    (review_cfg, review_root), (pricing_cfg, pricing_root) = instances
    name = db_names()
    review_app = create_instance_app(review_cfg, review_root, dsn(name),
                                     synthetic_users={"alice": "Synthetic-Alice-123"})
    async with review_app.router.lifespan_context(review_app):
        pass
    with psycopg.connect(sync_dsn(name)) as conn:
        before_tables = {row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall()}
        binding_before = conn.execute(
            "SELECT instance_id, package_id, package_version FROM foundation_instance_binding"
        ).fetchone()
    wrong = create_instance_app(pricing_cfg, pricing_root, dsn(name), synthetic_users={})
    with pytest.raises(RuntimeError, match="已绑定到其他实例"):
        async with wrong.router.lifespan_context(wrong):
            pass
    with psycopg.connect(sync_dsn(name)) as conn:
        after_tables = {row[0] for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall()}
        binding_after = conn.execute(
            "SELECT instance_id, package_id, package_version FROM foundation_instance_binding"
        ).fetchone()
        doc_count = conn.execute("SELECT count(*) FROM review_lab_documents").fetchone()[0]
    assert after_tables == before_tables  # 拒绝前未新增 pricing_lab_quotes 等任何表
    assert binding_after == binding_before
    assert doc_count == 6  # 错绑拒绝后六条种子记录不变


async def test_migrate_cli_refuses_wrongly_bound_database(instances, db_names, tmp_path):
    """独立迁移入口（tools/db.py）同样先验绑定：错绑拒绝且不写入领域表。"""
    import subprocess
    import sys
    from pathlib import Path

    from foundation.instance import create_instance_app

    (review_cfg, review_root), _ = instances
    name = db_names()
    app = create_instance_app(review_cfg, review_root, dsn(name), synthetic_users={})
    async with app.router.lifespan_context(app):
        pass
    # 把 pricing-lab 的独立迁移指向已绑定 review-lab 的库：必须在任何迁移前拒绝
    result = subprocess.run(
        [sys.executable, "tools/db.py", "--instance", "pricing-lab", "migrate"],
        cwd=str(Path(__file__).resolve().parents[2]),
        env={"PATH": "/usr/bin:/bin", "CF_DB_URL_PRICING_LAB": dsn(name)},
        capture_output=True, text=True)
    assert result.returncode != 0, result.stdout + result.stderr
    with psycopg.connect(sync_dsn(name)) as conn:
        pricing_table = conn.execute(
            "SELECT to_regclass('public.pricing_lab_quotes')").fetchone()[0]
    assert pricing_table is None


async def test_binding_regressions_fresh_and_restart(instances, db_names):
    """回归：空库初始化、同实例重启、双实例各自迁移仍正常。"""
    from foundation.instance import create_instance_app

    (review_cfg, review_root), (pricing_cfg, pricing_root) = instances
    first, second = db_names(), db_names()
    app = create_instance_app(review_cfg, review_root, dsn(first), synthetic_users={})
    async with app.router.lifespan_context(app):
        pass
    async with app.router.lifespan_context(app):  # 同实例重启（幂等迁移 + 绑定复核）
        pass
    other = create_instance_app(pricing_cfg, pricing_root, dsn(second), synthetic_users={})
    async with other.router.lifespan_context(other):
        pass
    with psycopg.connect(sync_dsn(first)) as conn:
        assert conn.execute("SELECT count(*) FROM review_lab_documents").fetchone()[0] == 6
    with psycopg.connect(sync_dsn(second)) as conn:
        assert conn.execute("SELECT count(*) FROM pricing_lab_quotes").fetchone()[0] == 6


# --------------------------------------------------------------- F08 错误脱敏与截断标记

async def test_failure_error_redacted_and_marked(pair):
    """注入合成凭据标记与超长异常：界面/响应、运行错误与审计均不出现标记，
    且截取/遮蔽有明确标识；定位所需的运行/事件信息保留。

    CF-WO-012 W03（F08 收紧）：非预期异常不再向用户回显内部原始文本（即使已
    脱敏/截断）——用户可见文案准确说明结果与下一步；脱敏+截断后的原始摘要
    转入 diagnostic 随审计留痕（标记仍在留痕中显式出现）。"""
    app = pair["apps"][0]
    alice = pair["clients"][0]
    await login(alice, "alice")
    canary = "FAKE_REVIEW_PASSWORD_MARKER"
    original = app.state.domain.run

    async def failing_run(_scene_id, _ctx):
        raise RuntimeError(f"synthetic_password={canary} " + "X" * 700)

    app.state.domain.run = failing_run
    try:
        _, run_id = await propose_note(alice, "f08-redact", "留痕截断与脱敏验证")
        run = await wait_run(alice, run_id, {"failed"})
    finally:
        app.state.domain.run = original
    assert canary not in (run["error"] or "")
    # W03：用户可见文案说明结果与下一步，不回显内部异常类型或原始内容
    assert "未完成" in run["error"] and "业务数据未修改" in run["error"]
    assert "RuntimeError" not in run["error"] and "synthetic_password" not in run["error"]
    messages = (await alice.get(f"/api/sessions/{run['conversation_id']}")).json()["messages"]
    last = messages[-1]["content"]
    assert canary not in last and "处理失败" in last
    assert "RuntimeError" not in last and "synthetic_password" not in last
    with psycopg.connect(sync_dsn(pair["names"][0])) as conn:
        row = conn.execute(
            "SELECT detail FROM foundation_audit WHERE run_id=%s AND event='run_failed' "
            "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    import json as jsonlib
    rendered = jsonlib.dumps(row[0], ensure_ascii=False)
    assert canary not in rendered
    # 定位信息保留：diagnostic 携带脱敏与截断标记（F08 标识移入留痕）
    assert "已脱敏" in rendered and "已截断" in rendered


def test_safe_error_text_unit():
    """脱敏规则单元级核验：连接串、键值凭据、认证头、令牌；截取有标记。"""
    from foundation.safety import safe_error_text

    cases = [
        "postgresql://user:Secret-Pass-123@db.internal:5432/app",
        "password=Synthetic-Pw-123",
        "token: sk-abcdef0123456789",
        "Authorization Bearer abcdef0123456789xyz",
        "DSN ...?password=TopSecret&sslmode=require",
    ]
    for sample in cases:
        rendered = safe_error_text(sample)
        for sensitive in ("Secret-Pass-123", "Synthetic-Pw-123", "abcdef0123456789",
                          "TopSecret"):
            assert sensitive not in rendered, (sample, rendered)
        assert "已脱敏" in rendered, (sample, rendered)
    long_text = "普通错误 " + "x" * 900
    rendered = safe_error_text(long_text, 120)
    assert rendered.endswith("…[已截断]") and len(rendered) <= 130
