"""CF-WO-006 W03：请求截点、授权与容量预算（端到端，本机合成）。

核对**实际模型输入**（替身捕获），而非最终回答：
- 历史只来自当前用户当前会话、受理截点前且领域允许的内容；跨页来源保留；
  其他用户/会话、被领域限制的对象内容不注入。
- 显式引用：同会话截点前有权限消息优先进入固定内容；不存在/他人/无权引用
  明确拒绝（422）；受理后迟到的消息不事后混入。
- 容量预算：近似 token 计数；裁剪在运行记录与实际输入中可见；固定内容超
  预算在受理期明确失败（不静默丢弃当前对象或请求）。
"""

from __future__ import annotations

import json

import psycopg
import pytest

from conftest import (captured_model_requests, create_instance_app, client_for,
                      doc_snapshot, dsn, login, new_session, sync_dsn, wait_run,
                      INSTANCES)

from foundation.contracts import ModelBinding  # noqa: E402


ROUTE = "foundation.route"


async def send_route(client, session: str, request_id: str, prompt: str,
                     page: dict | None = None, references: list[str] | None = None,
                     delay_ms: int = 5, hold: bool = False):
    body = {"request_id": request_id, "scene_id": ROUTE, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms, "hold_result": hold}
    if references:
        body["references"] = {"message_ids": references}
    return await client.post(f"/api/sessions/{session}/turns", json=body)


async def clarify_script(model):
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "clarify", "question": "补充说明一下？"},
                               ensure_ascii=False)}])


async def explicit_turn(client, session: str, request_id: str, prompt: str,
                        page: dict | None = None,
                        scene: str = "review_lab.nl_trial_note"):
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": scene, "prompt": prompt,
        "page": page or doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"succeeded"})
    return run


async def test_references_valid_and_invalid(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 先在另一页面产生一条同会话消息（跨页来源）
    await explicit_turn(client, session, "ref-seed-1", "列表页读取资料",
                        page={"page_id": "review_lab.list",
                              "object": {"type": "review_lab.document", "id": "001",
                                         "version": "1"},
                              "draft": {}},
                        scene="review_lab.read_document")
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    seed = next(m for m in conversation["messages"]
                if m["role"] == "user" and "列表页读取资料" in m["content"])
    # 有效引用：进入固定内容（不受历史预算裁剪影响）
    await clarify_script(model)
    response = await send_route(client, session, "ctx-ref-1", "参考我引用的内容处理",
                                references=[seed["id"]])
    assert response.status_code == 202, response.text
    await wait_run(client, response.json()["id"], {"succeeded"})
    captured = await captured_model_requests(model)
    current = captured[0]["payload"]["messages"][-1]["content"]
    assert "用户明确引用" in current and "列表页读取资料" in current
    # 不存在的引用 → 422
    response = await send_route(client, session, "ctx-ref-2", "x",
                                references=["ffffffffffffffffffffffffffffffff"])
    assert response.status_code == 422, response.text
    # 重复引用 → 422
    response = await send_route(client, session, "ctx-ref-3", "x",
                                references=[seed["id"], seed["id"]])
    assert response.status_code == 422, response.text


async def test_references_other_session_and_other_user_rejected(review_model_env):
    env = review_model_env
    client = env["client"]
    session_a = await new_session(client, "甲会话")
    await explicit_turn(client, session_a, "ref-seed-a", "甲会话内容")
    conversation = (await client.get(f"/api/sessions/{session_a}")).json()
    seed = conversation["messages"][0]
    session_b = await new_session(client, "乙会话")
    # 另一会话的消息 → 422
    response = await send_route(client, session_b, "ctx-ref-b", "x",
                                references=[seed["id"]])
    assert response.status_code == 422, response.text
    # 另一用户：bob 引用 alice 的消息 → 422（不泄露存在性）
    bob = await client_for(env["app"])
    await login(bob, "bob")
    bob_session = await new_session(bob, "bob 会话")
    response = await bob.post(f"/api/sessions/{bob_session}/turns", json={
        "request_id": "ctx-ref-bob", "scene_id": ROUTE, "prompt": "x",
        "page": doc_snapshot(), "references": {"message_ids": [seed["id"]]},
        "delay_ms": 5})
    assert response.status_code == 422, response.text


async def test_other_user_and_denied_history_not_injected(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    # alice 的会话含有独特内容
    alice_session = await new_session(client, "alice 会话")
    await explicit_turn(client, alice_session, "ctx-alice-1",
                        "alice 特有的旧问题标记甲")
    # bob 发起路由：模型输入不得包含 alice 会话内容
    bob = await client_for(env["app"])
    await login(bob, "bob")
    bob_session = await new_session(bob, "bob 会话")
    await clarify_script(model)
    response = await send_route(bob, bob_session, "ctx-bob-1", "bob 的新请求")
    assert response.status_code == 202, response.text
    await wait_run(bob, response.json()["id"], {"succeeded"})
    captured = await captured_model_requests(model)
    contents = json.dumps(captured[0]["payload"]["messages"], ensure_ascii=False)
    assert "标记甲" not in contents
    assert "bob 的新请求" in contents
    # 领域限制对象的历史不注入：同会话中 doc 002 的消息在 002 被限制后不得进入
    await model["client"].post("/test/reset")
    await explicit_turn(client, alice_session, "ctx-doc2-1", "针对第二份资料的问题",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as conn:
        conn.execute("UPDATE review_lab_documents SET visibility='restricted' "
                     "WHERE id='002'")
    await clarify_script(model)
    response = await send_route(client, alice_session, "ctx-after-deny", "新的路由请求")
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"succeeded"})
    captured = await captured_model_requests(model)
    contents = json.dumps(captured[0]["payload"]["messages"], ensure_ascii=False)
    assert "针对第二份资料的问题" not in contents
    meta = run["snapshot"]["history_meta"]
    assert meta["denied_by_domain"] >= 1


async def test_acceptance_cut_excludes_late_messages(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await clarify_script(model)
    # 路由请求带测试屏障：受理后、执行前再发一条消息（seq 在截点之后）
    response = await send_route(client, session, "ctx-cut-1", "截点前的路由请求",
                                hold=True)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    await explicit_turn(client, session, "ctx-cut-late", "迟到消息标记乙")
    await client.post(f"/api/test/runs/{run_id}/release")
    await wait_run(client, run_id, {"succeeded"})
    captured = await captured_model_requests(model)
    contents = json.dumps(captured[0]["payload"]["messages"], ensure_ascii=False)
    assert "截点前的路由请求" in contents
    assert "迟到消息标记乙" not in contents


async def test_budget_truncation_visible_and_over_budget_fails(review_model_env):
    env = review_model_env
    model = env["model"]
    instance, root = INSTANCES[0]
    # 小容量实例：预算只够最近一个片段
    small = instance.model_copy(update={"models": {"default": ModelBinding(
        base_url=model["base"], model="cf-synthetic-nl",
        context_capacity=1600, output_reserve=100, timeout_ms=3000)}})
    app = create_instance_app(small, root, dsn(env["db"]),
                              synthetic_users={"alice": "Synthetic-Alice-123"})
    async with app.router.lifespan_context(app):
        client = await client_for(app)
        await login(client, "alice")
        session = await new_session(client)
        # 片段约 545 近似 token；预算 = 1600 − 100 − 固定内容(约 1291) ≈ 209 < 545
        long_prompt = "较早的长问题" + "长" * 490
        await explicit_turn(client, session, "ctx-budget-1", long_prompt)
        await clarify_script(model)
        response = await send_route(client, session, "ctx-budget-2", "新的短请求")
        assert response.status_code == 202, response.text
        run = await wait_run(client, response.json()["id"], {"succeeded"})
        meta = run["snapshot"]["history_meta"]
        assert meta["budget"]["unit"] == "approx_token"
        assert meta["truncated"] is True and meta["omitted_allowed"] >= 1
        captured = await captured_model_requests(model)
        contents = json.dumps(captured[0]["payload"]["messages"], ensure_ascii=False)
        assert "较早的长问题" not in contents
        assert "新的短请求" in contents
    # 固定内容本身超预算：容量触底仍放不下菜单/说明 → 受理期明确失败（422）
    tiny = instance.model_copy(update={"models": {"default": ModelBinding(
        base_url=model["base"], model="cf-synthetic-nl",
        context_capacity=512, output_reserve=100, timeout_ms=3000)}})
    app2 = create_instance_app(tiny, root, dsn(env["db"]),
                               synthetic_users={"alice": "Synthetic-Alice-123"})
    async with app2.router.lifespan_context(app2):
        client2 = await client_for(app2)
        await login(client2, "alice")
        session2 = await new_session(client2)
        response = await send_route(client2, session2, "ctx-budget-3", "x")
        assert response.status_code == 422, response.text
        assert "超出" in response.json()["detail"]


async def test_explicit_scene_and_page_direct_unaffected_by_route(review_model_env):
    """显式选场景与页面直接运行保持既有语义（不经模型，无路由步骤）。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    run = await explicit_turn(client, session, "ctx-explicit-1", "明确选择试算")
    assert run["scene_id"] == "review_lab.nl_trial_note"
    assert not any(s.get("route") for s in run["steps"])
    response = await client.post("/api/runs", json={
        "request_id": "ctx-page-1", "scene_id": "review_lab.nl_trial_note",
        "page": doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    # 模型替身未收到任何请求（两条路径都不经模型）
    assert (await captured_model_requests(model)) == []
