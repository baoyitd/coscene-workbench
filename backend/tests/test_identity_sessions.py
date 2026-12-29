"""W02 用户与实例 / W03 多会话持久。"""

from __future__ import annotations

import pytest

from conftest import USERS, dsn, login, new_session


async def test_two_users_login_and_isolation(pair):
    review_a, review_b = pair["clients"][0], pair["clients"][1]
    await login(review_a, "alice")
    me = (await review_a.get("/api/me")).json()
    assert me["username"] == "alice" and me["instance_id"] == "review-lab"
    session_a = await new_session(review_a, "A 的会话")
    await review_a.post(f"/api/sessions/{session_a}/turns", json={
        "request_id": "iso-1", "scene_id": "review_lab.read_document", "prompt": "读资料",
        "page": {"page_id": "review_lab.list",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {}}, "delay_ms": 10})
    await login(review_b, "bob")
    me_b = (await review_b.get("/api/me")).json()
    assert me_b["username"] == "bob" and me_b["id"] != me["id"]
    # 未授权内容不可见：直接替换会话 ID
    hijack = await review_b.get(f"/api/sessions/{session_a}")
    assert hijack.status_code == 404
    # 空会话列表只包含自己的
    titles = [item["title"] for item in (await review_b.get("/api/sessions")).json()]
    assert "A 的会话" not in titles


async def test_forge_user_field_ignored_and_fake_session(pair):
    alice = pair["clients"][0]
    await login(alice, "alice")
    # 客户端自报用户字段无效（Strict 模型拒绝额外字段；即便接受也以服务端为准）
    response = await alice.post("/api/sessions", json={"title": "试", "owner_id": "bob"})
    assert response.status_code in (422, 201)
    if response.status_code == 201:
        listing = (await alice.get("/api/sessions")).json()
        assert "试" in [item["title"] for item in listing]
    # 伪造用户登录必须失败
    anon = pair["apps"][0]
    from conftest import client_for
    async with await client_for(anon) as attacker:
        bad = await attacker.post("/api/auth/login", data={"username": "nobody", "password": "x"})
        assert bad.status_code == 400
        forged = await attacker.get("/api/me", headers={"X-User": "alice"})
        assert forged.status_code == 401
        fake_run = await attacker.get("/api/runs/deadbeef",
                                      headers={"Cookie": "cf_review-lab=fake-token"})
        assert fake_run.status_code == 401


async def test_runs_and_actions_not_cross_user(pair):
    from conftest import wait_run
    alice, bob = pair["clients"][0], pair["clients"][1]
    await login(alice, "alice")
    session = await new_session(alice)
    response = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "own-1", "scene_id": "review_lab.suggest_note", "prompt": "建议",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"note": "A 的草稿"}, "draft_base_version": "1"}, "delay_ms": 10})
    run_a = await wait_run(alice, response.json()["id"], {"waiting_action"})
    await login(bob, "bob")
    assert (await bob.get(f"/api/runs/{run_a['id']}")).status_code == 404
    assert (await bob.get(f"/api/actions/{run_a['action']['id']}")).status_code == 404
    decide = await bob.post(f"/api/actions/{run_a['action']['id']}/decision",
                            json={"decision": "confirm"})
    assert decide.status_code == 404  # 无权用户不能确认他人动作


async def test_logout_and_disable_revokes(pair):
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from foundation.data import Account
    alice = pair["clients"][0]
    await login(alice, "alice")
    assert (await alice.get("/api/me")).status_code == 200
    # 退出后旧登录态（数据库令牌）失效
    await alice.post("/api/auth/logout")
    assert (await alice.get("/api/me")).status_code == 401
    # bob 先登录取得登录态，再停用账号：旧登录态立即失效（每次请求重新检查）
    bob = pair["clients"][1]
    await login(bob, "bob")
    assert (await bob.get("/api/me")).status_code == 200
    engine = create_async_engine(dsn(pair["names"][1]))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db, db.begin():
        await db.execute(update(Account).where(Account.username == "bob").values(is_active=False))
    await engine.dispose()
    assert (await bob.get("/api/me")).status_code == 401


async def test_wrong_password_rejected(pair):
    client = pair["clients"][0]
    response = await client.post("/api/auth/login",
                                 data={"username": "alice", "password": "wrong-password"})
    assert response.status_code == 400
    assert (await client.get("/api/me")).status_code == 401


async def test_multi_sessions_persist_across_restart(pair, db_names):
    """真实重启：同一临时库上重建应用（等同服务进程重启），会话仍找回。"""
    from foundation.instance import create_instance_app
    from conftest import INSTANCES, client_for
    alice = pair["clients"][0]
    await login(alice, "alice")
    s1 = await new_session(alice, "会话一")
    s2 = await new_session(alice, "会话二")
    r1 = await alice.post(f"/api/sessions/{s1}/turns", json={
        "request_id": "ms-1", "scene_id": "review_lab.read_document", "prompt": "一号会话",
        "page": {"page_id": "review_lab.list",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {}}, "delay_ms": 10})
    from conftest import wait_run
    await wait_run(alice, r1.json()["id"], {"succeeded"})
    # 重启（新 app 实例 = 新进程等价），绑定同一数据库
    instance, root = INSTANCES[0]
    restarted = create_instance_app(instance, root, dsn(pair["names"][0]),
                                    synthetic_users=USERS)
    async with restarted.router.lifespan_context(restarted):
        async with await client_for(restarted) as fresh:
            await login(fresh, "alice")
            listing = (await fresh.get("/api/sessions")).json()
            ids = [item["id"] for item in listing]
            assert s1 in ids and s2 in ids
            session_one = (await fresh.get(f"/api/sessions/{s1}")).json()
            assert any("一号会话" in message["content"] for message in session_one["messages"])
            session_two = (await fresh.get(f"/api/sessions/{s2}")).json()
            assert session_two["messages"] == []
            # 另一用户重启后也看不到她的会话
            await fresh.post("/api/auth/logout")
            await login(fresh, "bob")
            assert s1 not in [item["id"] for item in (await fresh.get("/api/sessions")).json()]


async def test_instance_databases_do_not_mix(pair):
    """两实例使用独立逻辑库：跨实例替换会话/动作 ID 不产生跨库读取。"""
    review, pricing = pair["clients"]
    await login(review, "alice")
    await login(pricing, "alice")
    session = await new_session(review, "审阅会话")
    assert (await pricing.get(f"/api/sessions/{session}")).status_code == 404
    assert (await pricing.get("/api/sessions")).json() == []
    # 实例 A 的登录 Cookie 不会在实例 B 生效（Cookie 名按实例区分）
    names = {cookie.name for cookie in review.cookies.jar}
    assert "cf_review-lab" in names and "cf_pricing-lab" not in names
    # 交换标识：把实例 A 的令牌值塞进实例 B 的 Cookie 名 → 服务端拒绝（独立令牌库）
    token_a = next(cookie.value for cookie in review.cookies.jar if cookie.name == "cf_review-lab")
    forged = await pricing.get("/api/me", headers={"Cookie": f"cf_pricing-lab={token_a}"})
    assert forged.status_code == 401
