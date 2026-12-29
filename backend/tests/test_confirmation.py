"""W08 确认权威 / W09 重复与竞争 / W10 拒绝、过期、失败 / W11 持久等待与响应丢失。

全部使用真实 PostgreSQL 的同库事务路径。
"""

from __future__ import annotations

import asyncio

import pytest
from conftest import dsn, login, new_session, sync_dsn, wait_run


async def propose_note(client, request_id: str, note: str, version: str = "1",
                       session: str | None = None, delay: int = 10):
    session = session or await new_session(client)
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "review_lab.suggest_note", "prompt": note,
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": version},
                 "draft": {"note": note}, "draft_base_version": version}, "delay_ms": delay})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"waiting_action", "failed"})
    return session, run


async def formal_note(client) -> dict:
    return (await client.get("/api/business/documents/001")).json()


async def test_unconfirmed_does_not_write_and_confirm_saves(pair):
    alice = pair["clients"][0]
    await login(alice, "alice")
    before = await formal_note(alice)
    _, run = await propose_note(alice, "conf-1", "确认路径草稿")
    assert run["action"]["status"] == "pending"
    # 未确认前业务数据不变
    assert await formal_note(alice) == before
    business_rows = (await alice.get("/api/domain/query/review_lab.documents")).json()["rows"]
    assert business_rows[0]["note"] == before["note"]
    outcome = await alice.post(f"/api/actions/{run['action']['id']}/decision",
                               json={"decision": "confirm"})
    assert outcome.status_code == 200
    body = outcome.json()
    assert body["status"] == "committed" and body["replayed"] is False
    saved = await formal_note(alice)
    assert saved["note"] == "[审阅建议] 确认路径草稿"
    assert saved["version"] == str(int(before["version"]) + 1)
    # 同事务：动作回执 + 运行状态 + 留痕 + 业务写入一致
    final_run = await alice.get(f"/api/runs/{run['id']}")
    assert final_run.json()["status"] == "succeeded"
    action = (await alice.get(f"/api/actions/{run['action']['id']}")).json()
    assert action["receipt"]["result"]["note"] == saved["note"]
    # 直接核对 PostgreSQL：动作、业务行、成功留痕同事务一致
    import psycopg
    with psycopg.connect(sync_dsn(pair["names"][0])) as conn:
        row = conn.execute("SELECT status, decision FROM foundation_actions WHERE id=%s",
                           (run["action"]["id"],)).fetchone()
        assert row == ("committed", "confirm")
        note = conn.execute("SELECT note, revision FROM review_lab_documents WHERE id='001'").fetchone()
        assert note[0] == saved["note"] and note[1] == 2
        audits = conn.execute(
            "SELECT event FROM foundation_audit WHERE action_id=%s ORDER BY id",
            (run["action"]["id"],)).fetchall()
        assert ("committed",) in audits


async def test_confirm_rejects_candidate_override_and_fake_fields(pair):
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run = await propose_note(alice, "conf-2", "冻结候选")
    action_id = run["action"]["id"]
    frozen = run["action"]["payload"]
    # 决定请求不允许携带新候选/来源/已确认标记（Strict 拒绝额外字段）
    override = await alice.post(f"/api/actions/{action_id}/decision", json={
        "decision": "confirm", "payload": {"note": "替换候选"}, "confirmed": True,
        "source": "human"})
    assert override.status_code == 422
    # 且冻结内容不因任何途径改变
    same = (await alice.get(f"/api/actions/{action_id}")).json()
    assert same["payload"] == frozen
    assert same["display"] == run["action"]["display"]


async def test_concurrent_duplicate_confirm_single_effect(pair):
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run = await propose_note(alice, "dup-1", "并发重复确认")
    action_id = run["action"]["id"]
    results = await asyncio.gather(*[
        alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
        for _ in range(4)])
    statuses = [item.json()["status"] for item in results if item.status_code == 200]
    assert statuses and all(status == "committed" for status in statuses)
    committed = [item for item in results if item.status_code == 200]
    replays = [item.json()["replayed"] for item in committed]
    assert replays.count(False) == 1 and replays.count(True) == len(replays) - 1
    saved = await formal_note(alice)
    assert saved["note"] == "[审阅建议] 并发重复确认"
    assert saved["version"] == "2"  # 只增加一次 = 只发生一次业务效果
    # 相同决定重放返回既有结果
    replay = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert replay.json()["replayed"] is True and replay.json()["receipt"] == committed[0].json()["receipt"]


async def test_opposite_decision_conflicts(pair):
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run = await propose_note(alice, "opp-1", "相反决定")
    action_id = run["action"]["id"]
    first = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "reject"})
    assert first.status_code == 200 and first.json()["status"] == "rejected"
    second = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert second.status_code == 409
    assert (await formal_note(alice))["note"] == "原始备注"


async def test_reject_then_confirm_never_writes(pair):
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run = await propose_note(alice, "rej-1", "拒绝后改判")
    action_id = run["action"]["id"]
    await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "reject"})
    # 拒绝不调用领域写入
    assert (await formal_note(alice))["note"] == "原始备注"
    flip = await alice.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert flip.status_code == 409
    assert (await formal_note(alice))["note"] == "原始备注"
    run_after = (await alice.get(f"/api/runs/{run['id']}")).json()
    assert run_after["status"] == "rejected"


async def test_two_actions_competing_same_version(pair):
    """两个不同动作针对同一旧版本竞争：至多一个成功，另一个明确过期/冲突。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run_a = await propose_note(alice, "race-a", "竞争草稿 A")
    _, run_b = await propose_note(alice, "race-b", "竞争草稿 B")
    assert run_a["action"]["target"]["version"] == run_b["action"]["target"]["version"]
    results = await asyncio.gather(
        alice.post(f"/api/actions/{run_a['action']['id']}/decision", json={"decision": "confirm"}),
        alice.post(f"/api/actions/{run_b['action']['id']}/decision", json={"decision": "confirm"}))
    codes = sorted(item.status_code for item in results)
    assert codes == [200, 409], [item.text for item in results]
    loser = [item for item in results if item.status_code == 409][0].json()
    assert "旧版本" in loser["detail"] or "过期" in loser["detail"] or "stale" in loser["detail"]
    saved = await formal_note(alice)
    assert saved["version"] == "2"  # 只有一次覆盖
    assert saved["note"] in ("[审阅建议] 竞争草稿 A", "[审阅建议] 竞争草稿 B")


async def test_page_change_makes_old_candidate_stale(pair):
    """普通页面先改变对象后，旧候选不得覆盖新值。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    _, run = await propose_note(alice, "stale-1", "旧候选")
    direct = await alice.post("/api/domain/operations/review_lab.save_note", json={
        "id": "001", "version": "1", "note": "页面直接改过"})
    assert direct.status_code == 200
    assert direct.json()["version"] == "2"
    confirm = await alice.post(f"/api/actions/{run['action']['id']}/decision",
                               json={"decision": "confirm"})
    assert confirm.status_code == 409
    assert "旧版本" in confirm.json()["detail"] or "刷新" in confirm.json()["detail"]
    action = (await alice.get(f"/api/actions/{run['action']['id']}")).json()
    assert action["status"] == "stale"
    assert (await formal_note(alice))["note"] == "页面直接改过"
    run_after = (await alice.get(f"/api/runs/{run['id']}")).json()
    assert run_after["status"] == "stale"


async def test_domain_validation_failure_not_partial(pair):
    """模拟领域校验拒绝（候选含不合规词）：业务写入和成功状态均不部分生效。"""
    from foundation.instance import create_instance_app
    from conftest import INSTANCES, client_for
    instance, root = INSTANCES[0]
    app = create_instance_app(instance, root, dsn(pair["names"][0]), synthetic_users={"eve": "Synthetic-Eve-123"})
    # 替换领域 apply：写入后抛错（模拟业务规则终检失败/领域异常）
    real_apply = app.state.domain.apply

    async def broken_apply(db, actor, operation, target, payload):
        result = await real_apply(db, actor, operation, target, {"note": "半途写入不应存在"})
        raise RuntimeError("模拟领域写入后抛错")

    app.state.domain.apply = broken_apply
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "eve", "Synthetic-Eve-123")
            _, run = await propose_note(client, "fail-1", "失败注入")
            before = await formal_note(client)
            outcome = await client.post(f"/api/actions/{run['action']['id']}/decision",
                                        json={"decision": "confirm"})
            assert outcome.status_code == 503
            # 无部分生效：业务表和动作/运行状态都未变化
            assert await formal_note(client) == before
            action = (await client.get(f"/api/actions/{run['action']['id']}")).json()
            assert action["status"] == "pending"
            assert "领域" in action["error"] or "事务" in action["error"]
            assert (await client.get(f"/api/runs/{run['id']}")).json()["status"] == "waiting_action"


async def test_domain_cannot_self_commit(pair):
    """领域试图通过受控事务接口自行提交：拒绝、整体回滚、不留下成功。"""
    from foundation.instance import create_instance_app
    from conftest import INSTANCES, client_for
    instance, root = INSTANCES[0]
    app = create_instance_app(instance, root, dsn(pair["names"][0]), synthetic_users={"eve": "Synthetic-Eve-123"})
    real_apply = app.state.domain.apply

    async def committing_apply(db, actor, operation, target, payload):
        await real_apply(db, actor, operation, target, payload)
        await db.commit()  # 受控事务句柄禁止提交

    app.state.domain.apply = committing_apply
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "eve", "Synthetic-Eve-123")
            before = await formal_note(client)
            _, run = await propose_note(client, "commit-1", "自行提交")
            outcome = await client.post(f"/api/actions/{run['action']['id']}/decision",
                                        json={"decision": "confirm"})
            assert outcome.status_code == 503
            assert await formal_note(client) == before
            action = (await client.get(f"/api/actions/{run['action']['id']}")).json()
            assert action["status"] == "pending"


async def test_pending_action_survives_restart_and_response_lost(pair):
    """W11：候选已保存后重启产品后端可在原会话找回并确认；
    确认已提交但响应丢失时，再查询/重发只返回原回执，不重复写入。"""
    from foundation.instance import create_instance_app
    from conftest import INSTANCES, ResponseLost, client_for
    alice = pair["clients"][0]
    await login(alice, "alice")
    session, run = await propose_note(alice, "lost-1", "重启找回候选")
    action_id = run["action"]["id"]
    instance, root = INSTANCES[0]

    # 1) 提交后响应丢失（真实后端等价注入）：重发同决定 → 回放原回执，版本只 +1
    restarted = create_instance_app(instance, root, dsn(pair["names"][0]), synthetic_users={"eve": "x"})

    fired = {"once": False}

    def lose_response():
        # 只模拟第一次提交后的响应丢失；重放查询不应再触发
        if not fired["once"]:
            fired["once"] = True
            raise ResponseLost("模拟已提交但响应丢失")

    gate = restarted.state.gate
    original_decide = gate.decide

    async def wrapped(action_id_, decision, actor, **kwargs):
        kwargs["post_commit"] = lose_response
        return await original_decide(action_id_, decision, actor, **kwargs)

    gate.decide = wrapped
    async with restarted.router.lifespan_context(restarted):
        async with await client_for(restarted) as client:
            await login(client, "alice")
            # 重启后原会话找回待确认动作
            session_view = (await client.get(f"/api/sessions/{session}")).json()
            waiting = [item for item in session_view["runs"] if item["action"]]
            assert waiting and waiting[0]["action"]["id"] == action_id
            assert waiting[0]["action"]["status"] == "pending"
            assert waiting[0]["status"] == "waiting_action"
            # 第一次决定：事务已提交但响应丢失
            with pytest.raises(ResponseLost):
                await client.post(f"/api/actions/{action_id}/decision",
                                  json={"decision": "confirm"})
            # 响应丢失后按动作 ID 查询：已是 committed，业务只写一次
            action = (await client.get(f"/api/actions/{action_id}")).json()
            assert action["status"] == "committed"
            saved = await formal_note(client)
            assert saved["note"] == "[审阅建议] 重启找回候选" and saved["version"] == "2"
            # 重发同决定只回放原回执，不重复写入
            replay = await client.post(f"/api/actions/{action_id}/decision",
                                       json={"decision": "confirm"})
            assert replay.status_code == 200 and replay.json()["replayed"] is True
            assert replay.json()["receipt"] == action["receipt"]
            assert (await formal_note(client))["version"] == "2"
