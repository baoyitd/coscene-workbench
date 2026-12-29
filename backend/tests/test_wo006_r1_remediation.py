"""CF-WO-006 R1 整改验证（本机合成，模型协议替身捕获实际请求）。

- R1-01：执行期撤权复核——受理后撤销当前对象/历史来源/显式引用来源，实际
  模型请求不发送撤权内容；读取路径（运行详情/会话）按源对象现行授权遮蔽；
  正向无撤权与受理截点迟到消息对照保留。
- R1-02：执行 Agent 获得同会话/截点/现行授权的历史与引用（"继续上一问"）；
  每次实际模型调用按容量预算闸检查（超限不发送）、输出预留即 max_tokens、
  工具回包增长后的轮次同样受限。
- R1-03：未允许工具与超限在任何工具执行前停止；工具失败即时中止（不执行
  后续模型/工具）；核对真实请求与步骤计数。
- R1-04：模型菜单经领域场景级授权过滤（合成策略：bob 不用 nl_explain），
  伪造选择不执行；另一用户正常；显式入口既有规则不变。
"""

from __future__ import annotations

import json

import psycopg
import pytest

from conftest import (captured_model_requests, client_for, create_instance_app,
                      doc_snapshot, dsn, login, new_session, sync_dsn, wait_run,
                      INSTANCES)

from foundation.contracts import ModelBinding  # noqa: E402


ROUTE = "foundation.route"


async def send_route(client, session: str, request_id: str, prompt: str,
                     page: dict | None = None, references: list[str] | None = None,
                     hold: bool = False, delay_ms: int = 5):
    body = {"request_id": request_id, "scene_id": ROUTE, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms, "hold_result": hold}
    if references:
        body["references"] = {"message_ids": references}
    response = await client.post(f"/api/sessions/{session}/turns", json=body)
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def explicit_turn(client, session: str, request_id: str, prompt: str,
                        page: dict | None = None,
                        scene: str = "review_lab.nl_trial_note"):
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": scene, "prompt": prompt,
        "page": page or doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    return await wait_run(client, response.json()["id"], {"succeeded"})


async def set_visibility(db_name: str, doc_id: str, visibility: str):
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as conn:
        conn.execute("UPDATE review_lab_documents SET visibility=%s WHERE id=%s",
                     (visibility, doc_id))


# ---------------------------------------------------------------- R1-01 执行期撤权

async def test_revoked_history_not_sent_and_masked_on_read(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 先在 doc 002 产生一条带合成标记的历史（另一页面对象）
    await explicit_turn(client, session, "r101-seed", "第二份资料的旧标记甲",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    # 阶段一（执行期复核）：受理路由请求（屏障持有），受理后撤销 doc 002 访问
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "clarify", "question": "补问？"},
                               ensure_ascii=False)}])
    run_id = await send_route(client, session, "r101-main", "处理当前资料", hold=True)
    await set_visibility(env["db"], "002", "restricted")
    await client.post(f"/api/test/runs/{run_id}/release")
    run = await wait_run(client, run_id, {"succeeded"})
    # 实际模型输入：不含已撤权的 doc 002 历史标记；含当前对象与正向内容
    captured = await captured_model_requests(model)
    assert len(captured) == 1
    contents = json.dumps(captured[0]["payload"]["messages"], ensure_ascii=False)
    assert "旧标记甲" not in contents
    assert "处理当前资料" in contents
    # 步骤留痕：执行期遮蔽计数（受理时选入、执行时按现行规则剔除）
    recheck = next((s for s in run["steps"] if s.get("history_recheck")), None)
    assert recheck and recheck["history_recheck"]["masked_after_accept"] >= 1
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    assert "旧标记甲" not in json.dumps(detail, ensure_ascii=False)
    await set_visibility(env["db"], "002", "normal")
    # 阶段二（读取遮蔽）：权限正常时执行一次路由（步骤含该历史明文），
    # 随后撤销来源权限——运行详情读取按源对象现行授权遮蔽，恢复后还原可见
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "clarify", "question": "补问？"},
                               ensure_ascii=False)}])
    run_id = await send_route(client, session, "r101-read", "再处理一次")
    run = await wait_run(client, run_id, {"succeeded"})
    route_step = next(s for s in run["steps"] if s.get("route") == ROUTE)
    assert "旧标记甲" in json.dumps(route_step["request"]["sent"], ensure_ascii=False)
    assert route_step["request"]["history_items"], "定位信息（message_id/对象）应保留"
    await set_visibility(env["db"], "002", "restricted")
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    route_step = next(s for s in detail["steps"] if s.get("route") == ROUTE)
    sent_text = json.dumps(route_step["request"]["sent"], ensure_ascii=False)
    assert "旧标记甲" not in sent_text
    assert "现行授权遮蔽" in sent_text
    assert route_step["request"]["history_items"], "遮蔽后定位信息仍保留"
    await set_visibility(env["db"], "002", "normal")


async def test_revoked_object_and_reference_fail_before_model_call(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    seed = await explicit_turn(client, session, "r102-seed", "引用来源标记乙",
                               page=doc_snapshot("002", "1", "第二份草稿"))
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    ref_message = next(m for m in conversation["messages"]
                       if "引用来源标记乙" in m["content"])
    # 场景一：受理后撤销显式引用来源 → 明确失败，替身零请求
    run_id = await send_route(client, session, "r102-ref", "按引用处理",
                              references=[ref_message["id"]], hold=True)
    await set_visibility(env["db"], "002", "restricted")
    await client.post(f"/api/test/runs/{run_id}/release")
    run = await wait_run(client, run_id, {"failed"})
    assert "引用" in run["error"] and "限制" in run["error"]
    assert (await captured_model_requests(model)) == []
    # 读取路径：冻结引用文本不再以明文出现在仍有权对象的运行详情中
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    snapshot_text = json.dumps(detail["snapshot"], ensure_ascii=False)
    assert "引用来源标记乙" not in snapshot_text
    assert "现行授权遮蔽" in snapshot_text
    # 场景二：受理后撤销当前对象 → 明确失败，替身仍零请求。
    # 撤权期间运行详情按既有规则 403——改为直接查库等待终态，再恢复权限核对
    run_id = await send_route(client, session, "r102-obj", "继续", hold=True)
    await set_visibility(env["db"], "001", "restricted")
    await client.post(f"/api/test/runs/{run_id}/release")
    final_status = None
    for _ in range(200):
        with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as conn:
            row = conn.execute("SELECT status, error FROM foundation_runs WHERE id=%s",
                               (run_id,)).fetchone()
        if row and row[0] in ("failed", "succeeded", "needs_review"):
            final_status = row
            break
        import asyncio
        await asyncio.sleep(0.1)
    await set_visibility(env["db"], "001", "normal")
    assert final_status is not None, "运行未在撤权期间结束"
    assert final_status[0] == "failed" and "当前对象" in (final_status[1] or "")
    assert (await captured_model_requests(model)) == []
    await set_visibility(env["db"], "002", "normal")
    # 正向对照：恢复权限后带引用正常工作
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "clarify", "question": "补问？"},
                               ensure_ascii=False)}])
    run_id = await send_route(client, session, "r102-ok", "再试一次",
                              references=[ref_message["id"]])
    run = await wait_run(client, run_id, {"succeeded"})
    captured = await captured_model_requests(model)
    assert len(captured) == 1
    assert "引用来源标记乙" in json.dumps(captured[0]["payload"]["messages"],
                                          ensure_ascii=False)


# ---------------------------------------------------------------- R1-02 Agent 上下文与预算

async def test_agent_receives_same_session_history(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 前一问（含合成标记），跨页来源
    await explicit_turn(client, session, "r103-seed", "上一问标记丙：资料背景",
                        page={"page_id": "review_lab.list",
                              "object": {"type": "review_lab.document", "id": "001",
                                         "version": "1"},
                              "draft": {}},
                        scene="review_lab.read_document")
    # 路由选择解释场景：执行 Agent 的模型输入必须包含前一问（"继续上一问"）
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "select", "scene_id": "review_lab.nl_explain",
                                "params": {}}, ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}]},
        {"content": "结合上一问继续解释"}])
    run_id = await send_route(client, session, "r103-follow", "继续上一问解释")
    run = await wait_run(client, run_id, {"succeeded"})
    captured = await captured_model_requests(model)
    assert len(captured) == 3  # 路由 + Agent 两回合
    agent_first = json.dumps(captured[1]["payload"]["messages"], ensure_ascii=False)
    assert "上一问标记丙" in agent_first, "执行 Agent 未收到同会话前一问上下文"
    assert "来源" in agent_first  # 历史带来源标注
    # 输出预留实际生效：请求携带 max_completion_tokens = 输出预留
    assert captured[1]["payload"].get("max_completion_tokens") == 800


async def test_agent_budget_gate_blocks_oversize_and_counts_tools(review_model_env):
    env = review_model_env
    model = env["model"]
    instance, root = INSTANCES[0]
    # 小容量：预算闸内固定内容（历史+载荷+工具定义）必然超限
    small = instance.model_copy(update={"models": {"default": ModelBinding(
        base_url=model["base"], model="cf-synthetic-nl",
        context_capacity=512, output_reserve=100, timeout_ms=3000)}})
    app = create_instance_app(small, root, dsn(env["db"]),
                              synthetic_users={"alice": "Synthetic-Alice-123"})
    async with app.router.lifespan_context(app):
        client = await client_for(app)
        await login(client, "alice")
        session = await new_session(client)
        # 显式 Agent 场景（review_note_agent 角色未声明模型→确定性替身，不经预算）；
        # 用声明模型的 nl_explain 显式入口验证：超限明确失败且不发送请求
        await model["client"].post("/test/script", json=[
            {"content": json.dumps({"kind": "select",
                                    "scene_id": "review_lab.nl_explain", "params": {}},
                                   ensure_ascii=False)}])
        response = await client.post(f"/api/sessions/{session}/turns", json={
            "request_id": "r103-budget-route", "scene_id": ROUTE,
            "prompt": "小容量下解释", "page": doc_snapshot(), "delay_ms": 5})
        # 路由自身固定内容已超 512-100 → 受理期 422（不发出超限请求）
        assert response.status_code == 422, response.text
        assert (await captured_model_requests(model)) == []
        # 显式入口（不经路由）：声明模型的场景同样在受理/执行前置拦截——长任务
        # 输入使固定内容必然超过 512−100（R2-02 后受理期即明确 422，不发出请求）
        response = await client.post(f"/api/sessions/{session}/turns", json={
            "request_id": "r103-budget-explicit", "scene_id": "review_lab.nl_explain",
            "prompt": "小容量显式解释" + "长" * 450, "page": doc_snapshot(),
            "delay_ms": 5})
        assert response.status_code == 422, response.text
        assert "超出" in response.json()["detail"]
        assert (await captured_model_requests(model)) == []


# ---------------------------------------------------------------- R1-03 工具失败立即停止、限制先于执行

async def test_disallowed_tool_stops_before_execution(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 替身先返回未允许工具，再返回合法工具：合法工具不得执行（Agent 只发一轮）
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "select", "scene_id": "review_lab.nl_explain",
                                "params": {}}, ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__digest_documents", "arguments": {}}]},
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}]},
        {"content": "不应到达"}])
    run_id = await send_route(client, session, "r104-badtool", "解释资料")
    run = await wait_run(client, run_id, {"failed"})
    assert "未允许的工具" in (run["error"] or "")
    captured = await captured_model_requests(model)
    assert len(captured) == 2, "合法工具回合与最终回答不得再发请求（路由 1 + Agent 1）"
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert tool_steps == [], "未允许的工具及其后续工具均未执行"


async def test_tool_limit_enforced_before_execution(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 一次响应 9 个工具（上限 8）：一个都不执行
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "select", "scene_id": "review_lab.nl_explain",
                                "params": {}}, ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}
                        for _ in range(9)]}])
    run_id = await send_route(client, session, "r104-nine", "解释资料")
    run = await wait_run(client, run_id, {"failed"})
    assert "超过上限" in (run["error"] or "")
    assert len(await captured_model_requests(model)) == 2
    assert [s for s in run["steps"] if s.get("tool")] == []
    # 多轮累计超限：第一轮 5 个允许，第二轮 4 个使累计 9 > 8 → 第二轮不执行
    await model["client"].post("/test/reset")
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "select", "scene_id": "review_lab.nl_explain",
                                "params": {}}, ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}
                        for _ in range(5)]},
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}
                        for _ in range(4)]},
        {"content": "不应到达"}])
    run_id = await send_route(client, session, "r104-cum", "解释资料")
    run = await wait_run(client, run_id, {"failed"})
    assert "超过上限" in (run["error"] or "")
    captured = await captured_model_requests(model)
    assert len(captured) == 3  # 路由 + Agent 两轮（第三轮未发）
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert len(tool_steps) == 5  # 第一轮 5 个真实执行，第二轮 0 个


async def test_tool_failure_stops_immediately(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 工具真实失败（合规检查拒绝）→ 后续模型回合不执行
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "select", "scene_id": "review_lab.nl_explain",
                                "params": {}}, ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__check_compliance",
                         "arguments": {"note": "违禁词示例"}}]},
        {"content": "不应到达"}])
    run_id = await send_route(client, session, "r104-toolfail", "解释资料")
    run = await wait_run(client, run_id, {"failed"})
    captured = await captured_model_requests(model)
    assert len(captured) == 2, "工具失败后不应再发模型请求"
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert len(tool_steps) == 1 and tool_steps[0]["status"] == "failed"
    assert "不应到达" not in json.dumps(run, ensure_ascii=False)


# ---------------------------------------------------------------- R1-04 菜单场景级授权

async def test_scene_level_authorization_filters_menu(review_model_env):
    env = review_model_env
    model = env["model"]
    alice = env["client"]
    bob = await client_for(env["app"])
    await login(bob, "bob")
    # bob：菜单不含 nl_explain（合成策略）；伪造选择被服务端拒绝、不执行
    bob_session = await new_session(bob, "bob 会话")
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "select", "scene_id": "review_lab.nl_explain",
                                "params": {}}, ensure_ascii=False)}])
    run_id = await send_route(bob, bob_session, "r105-bob", "解释资料")
    run = await wait_run(bob, run_id, {"failed"})
    assert "菜单外" in (run["error"] or "") or "未授权" in (run["error"] or "")
    captured = await captured_model_requests(model)
    menu_text = captured[0]["payload"]["messages"][0]["content"]
    menu = json.loads(menu_text.split("允许菜单：", 1)[1].strip())
    menu_ids = [item["scene_id"] for item in menu]
    assert "review_lab.nl_explain" not in menu_ids
    assert "review_lab.nl_trial_note" in menu_ids
    # alice：同一页面对象，菜单包含且可用
    await model["client"].post("/test/script", json=[
        {"content": json.dumps({"kind": "select", "scene_id": "review_lab.nl_explain",
                                "params": {}}, ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}]},
        {"content": "alice 的解释"}])
    alice_session = await new_session(alice, "alice 会话")
    run_id = await send_route(alice, alice_session, "r105-alice", "解释资料")
    run = await wait_run(alice, run_id, {"succeeded"})
    captured = await captured_model_requests(model)
    menu_text = captured[1]["payload"]["messages"][0]["content"]
    assert "review_lab.nl_explain" in menu_text
    # 显式入口既有规则不变：bob 显式选择 nl_trial_note 不受场景级菜单策略影响
    # （该策略仅作用于模型菜单；显式/页面入口由 prepare 与清单声明约束）
    response = await bob.post(f"/api/sessions/{bob_session}/turns", json={
        "request_id": "r105-bob-explicit", "scene_id": "review_lab.nl_trial_note",
        "prompt": "bob 显式试算", "page": doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    await wait_run(bob, response.json()["id"], {"succeeded"})


async def test_explicit_agent_synthetic_path_regression(review_model_env):
    """R1-03/R1-02 回归：未声明模型资源的角色保持确定性替身路径（不经协议替身、
    工具按声明真实执行、连续上下文仅进入模型消息不破坏既有输出形态）。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    doc = (await client.get("/api/business/documents/001")).json()
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r106-synthetic", "scene_id": "review_lab.review_note_agent",
        "prompt": "确定性 Agent 回归",
        "page": doc_snapshot("001", doc["version"], "确定性回归草稿"),
        "delay_ms": 5})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"waiting_action"})
    assert run["action"]["payload"]["note"] == "[Agent 审阅建议] 确定性回归草稿"
    # 不经模型协议替身
    assert (await captured_model_requests(model)) == []
