"""CF-WO-006 W02/W03：受控自然语言场景选择、补问与授权上下文（端到端，本机合成）。

- 三个注册场景经"由工作请求选择场景"入口（foundation.route）到达：查询/解释
  （标准 Agent 经公共模型接口真实调用工具）、未保存草稿试算、正式修改候选；
  模型协议替身返回可控 select/clarify/tool_calls，底座执行结果以替身捕获与
  数据库状态为准。固定响应不视为真实自然语言理解证据。
- 菜单只含当前页面已登记、公开、可选择的场景；未知场景、伪造工具调用、
  未声明参数被服务端拒绝；模型未配置时请求明确失败，代码场景与普通入口不受影响。
- 上下文：同会话、受理截点前、领域允许的历史；显式引用优先；跨用户/会话内容
  不注入；近似 token 预算裁剪可见；超预算明确失败。
"""

from __future__ import annotations

import json

import pytest

from conftest import (captured_model_requests, create_instance_app, client_for,
                      doc_snapshot, dsn, login, new_session, wait_run, INSTANCES)


ROUTE = "foundation.route"


async def send_route(client, session: str, request_id: str, prompt: str,
                     page: dict | None = None, references: list[str] | None = None,
                     delay_ms: int = 5, hold: bool = False):
    body = {"request_id": request_id, "scene_id": ROUTE, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms, "hold_result": hold}
    if references:
        body["references"] = {"message_ids": references}
    response = await client.post(f"/api/sessions/{session}/turns", json=body)
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def script(model, items: list[dict]):
    response = await model["client"].post("/test/script", json=items)
    assert response.status_code == 200, response.text


async def select(model, scene_id: str, params: dict | None = None, *rest):
    """预置：路由选择 + 后续响应（场景内模型回合，如有）。"""
    await script(model, [{"content": json.dumps(
        {"kind": "select", "scene_id": scene_id, "params": params or {}},
        ensure_ascii=False)}, *rest])


async def test_route_to_explain_scene_uses_model_and_tools(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 路由 select → Agent 回合：模型请求工具调用 → 工具回包后最终回答
    await select(model, "review_lab.nl_explain", {"focus": "缺失信息"},
                 {"tool_calls": [{"name": "review_lab__read_document",
                                  "arguments": {"id": "001"}}]},
                 {"tool_calls": [{"name": "review_lab__check_compliance",
                                  "arguments": {"note": "原始备注"}}]},
                 {"content": "资料《合成资料 A》已有标题与备注；缺少复核结论"})
    run_id = await send_route(client, session, "nl-explain-1",
                              "解释当前资料，重点关注缺失信息")
    run = await wait_run(client, run_id, {"succeeded"})
    assert run["scene_id"] == "review_lab.nl_explain"
    assert "资料解释" in run["result"]["display"]
    assert "缺少复核结论" in run["result"]["display"]
    # 步骤：路由模型调用 + Agent 记录 + 两个真实工具调用
    route_step = next(s for s in run["steps"] if s.get("route") == ROUTE)
    assert route_step["decision"]["scene_id"] == "review_lab.nl_explain"
    assert route_step["decision"]["params"] == {"focus": "缺失信息"}
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert {s["tool"] for s in tool_steps} == {"review_lab.read_document",
                                               "review_lab.check_compliance"}
    agent_step = next(s for s in run["steps"] if s.get("agent_model"))
    # CF-WO-009 W02：声明模型资源按中性“模型资源”表述，不再无条件声称非真实模型
    assert "cf-synthetic-nl" in agent_step["agent_model"]
    assert "模型资源" in agent_step["agent_model"]
    assert "非真实模型" not in agent_step["agent_model"]
    # 协议证据：替身实际收到 路由 1 次 + Agent 模型回合 3 次（两次工具调用
    # 回合 + 最终回答）共 4 次请求；Agent 请求携带真实工具定义（OpenAI 形态）
    captured = await captured_model_requests(model)
    assert len(captured) == 4
    route_payload = captured[0]["payload"]
    assert route_payload["model"] == "cf-synthetic-nl"
    system = route_payload["messages"][0]
    assert system["role"] == "system" and "允许菜单" in system["content"]
    assert route_payload["messages"][-1]["role"] == "user"
    assert "解释当前资料" in route_payload["messages"][-1]["content"]
    agent_payload = captured[1]["payload"]
    tool_names = [t["function"]["name"] for t in agent_payload.get("tools", [])]
    assert set(tool_names) == {"review_lab__read_document",
                               "review_lab__check_compliance"}
    tool_roles = [m["role"] for m in captured[2]["payload"]["messages"]]
    assert "tool" in tool_roles  # 工具回包以 tool 角色回到模型
    final_roles = [m["role"] for m in captured[3]["payload"]["messages"]]
    assert tool_roles.count("tool") >= 1 and "tool" in final_roles


async def test_route_to_trial_scene_no_write(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await select(model, "review_lab.nl_trial_note")
    run_id = await send_route(client, session, "nl-trial-1", "试算一下这个草稿备注")
    run = await wait_run(client, run_id, {"succeeded"})
    assert "草稿试算" in run["result"]["display"] and "未保存" in run["result"]["display"]
    assert run["action"] is None
    # 无任何业务写入
    document = await client.get("/api/business/documents/001")
    assert document.json()["note"] == "原始备注"


async def test_route_to_propose_scene_confirm_and_reject(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    before = (await client.get("/api/business/documents/001")).json()
    # ③ 候选：模型选择 → 公共冻结候选；确认前零写入
    await select(model, "review_lab.nl_propose_note")
    run_id = await send_route(client, session, "nl-propose-1", "按草稿形成修改候选")
    run = await wait_run(client, run_id, {"waiting_action"})
    action = run["action"]
    assert action["status"] == "pending"
    assert action["payload"]["note"] == "[审阅建议] 需要复核"
    unchanged = (await client.get("/api/business/documents/001")).json()
    assert unchanged["note"] == before["note"] and unchanged["version"] == before["version"]
    # 人工确认 → 领域规则保存、页面回读；重复确认幂等
    decision = await client.post(f"/api/actions/{action['id']}/decision",
                                 json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    replay = await client.post(f"/api/actions/{action['id']}/decision",
                               json={"decision": "confirm"})
    assert replay.status_code == 200, replay.text
    saved = (await client.get("/api/business/documents/001")).json()
    assert saved["note"] == "[审阅建议] 需要复核" and saved["version"] != before["version"]
    # 拒绝路径：新候选不采用 → 无额外写入、无错误
    await select(model, "review_lab.nl_propose_note")
    current = (await client.get("/api/business/documents/001")).json()
    run2_id = await send_route(
        client, session, "nl-propose-2", "再形成一次候选",
        page=doc_snapshot("001", current["version"], "第二次草稿"))
    run2 = await wait_run(client, run2_id, {"waiting_action"})
    reject = await client.post(f"/api/actions/{run2['action']['id']}/decision",
                               json={"decision": "reject"})
    assert reject.status_code == 200, reject.text
    final = (await client.get("/api/business/documents/001")).json()
    assert final["note"] == saved["note"] and final["version"] == saved["version"]


async def test_clarify_then_continue_same_session(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await script(model, [
        {"content": json.dumps({"kind": "clarify",
                                "question": "要查询解释、草稿试算还是形成修改候选？"},
                               ensure_ascii=False)},
        {"content": json.dumps({"kind": "select", "scene_id": "review_lab.nl_trial_note",
                                "params": {}}, ensure_ascii=False)}])
    first_id = await send_route(client, session, "nl-clarify-1", "帮我处理一下")
    first = await wait_run(client, first_id, {"succeeded"})
    assert first["result"]["value"]["kind"] == "clarify"
    assert first["action"] is None
    # 补问是会话内可见消息，不产生正式写入
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    assert any("需要补充信息" in m["content"] for m in conversation["messages"]
               if m["role"] == "assistant")
    # 后续回答完成一次工作；第二次模型输入包含原问题与补问（同会话历史）
    second_id = await send_route(client, session, "nl-clarify-2", "那就试算草稿")
    second = await wait_run(client, second_id, {"succeeded"})
    assert second["scene_id"] == "review_lab.nl_trial_note"
    captured = await captured_model_requests(model)
    assert len(captured) == 2
    contents = json.dumps(captured[1]["payload"]["messages"], ensure_ascii=False)
    assert "帮我处理一下" in contents          # 原问题在历史中
    assert "要查询解释、草稿试算还是形成修改候选" in contents  # 补问在历史中
    assert "那就试算草稿" in contents          # 当前请求


async def test_unknown_scene_forged_tool_and_bad_params_rejected(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 菜单外场景（含正式写入操作伪装）
    await script(model, [{"content": json.dumps(
        {"kind": "select", "scene_id": "review_lab.save_note", "params": {}})}])
    run_id = await send_route(client, session, "nl-bad-1", "直接保存")
    run = await wait_run(client, run_id, {"failed"})
    assert "菜单外" in run["error"] and run["action"] is None
    # 路由响应伪造工具调用
    await script(model, [{"tool_calls": [{"name": "review_lab__save", "arguments": {}}]}])
    run_id = await send_route(client, session, "nl-bad-2", "调用保存工具")
    run = await wait_run(client, run_id, {"failed"})
    assert "工具调用" in run["error"] and run["action"] is None
    # 未声明参数
    await script(model, [{"content": json.dumps(
        {"kind": "select", "scene_id": "review_lab.nl_trial_note",
         "params": {"note": "注入内容"}})}])
    run_id = await send_route(client, session, "nl-bad-3", "试算")
    run = await wait_run(client, run_id, {"failed"})
    assert "未声明的参数" in run["error"]
    # 三次拒绝均未产生任何业务写入
    document = (await client.get("/api/business/documents/001")).json()
    assert document["note"] == "原始备注"


async def test_menu_filtered_by_page_and_selectability(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await select(model, "review_lab.nl_trial_note")
    run_id = await send_route(client, session, "nl-menu-1", "试算草稿")
    await wait_run(client, run_id, {"succeeded"})
    captured = await captured_model_requests(model)
    menu_text = captured[0]["payload"]["messages"][0]["content"]
    menu = json.loads(menu_text.split("允许菜单：", 1)[1].strip())
    ids = [item["scene_id"] for item in menu]
    # 当前页面已登记可选择场景在菜单内；演示场景显式排除；其他页面场景不在
    assert "review_lab.nl_explain" in ids
    assert "review_lab.nl_trial_note" in ids
    assert "review_lab.nl_propose_note" in ids
    assert "review_lab.failing_demo" not in ids
    assert "review_lab.overview_digest" not in ids      # 其他页面
    assert "review_lab.suggest_score" not in ids        # 其他页面
    assert not any("save" in item for item in ids)      # 无正式写入操作


async def test_model_unconfigured_fails_route_but_code_scenes_work(review_model_env):
    """模型未配置可信端点：路由请求在受理期明确失败（503）；
    明确选场景的代码场景、登录与普通页面不受影响。"""
    import os
    env = review_model_env
    name = env["db"]
    instance, root = INSTANCES[0]
    os.environ.pop("CF_MODEL_DEFAULT_URL", None)
    # instances.json 默认端点指向 15211（未运行）→ 端点不可用；
    # 另建无模型配置实例应用验证"未配置"路径
    app_no_model = create_instance_app(
        instance.model_copy(update={"models": {}}), root, dsn(name),
        synthetic_users={"alice": "Synthetic-Alice-123"})
    async with app_no_model.router.lifespan_context(app_no_model):
        client = await client_for(app_no_model)
        await login(client, "alice")
        session = await new_session(client)
        response = await client.post(f"/api/sessions/{session}/turns", json={
            "request_id": "nl-nomodel-1", "scene_id": ROUTE, "prompt": "处理一下",
            "page": doc_snapshot(), "delay_ms": 5})
        assert response.status_code == 503, response.text
        assert "未配置" in response.json()["detail"]
        # 代码场景不受影响（明确选场景）
        response = await client.post(f"/api/sessions/{session}/turns", json={
            "request_id": "nl-nomodel-2", "scene_id": "review_lab.read_document",
            "prompt": "读取当前资料",
            "page": {"page_id": "review_lab.list",
                     "object": {"type": "review_lab.document", "id": "001",
                                "version": "1"},
                     "draft": {}},
            "delay_ms": 5})
        assert response.status_code == 202, response.text
        run = await wait_run(client, response.json()["id"], {"succeeded"})
        assert "合成资料 A" in run["result"]["display"]
        # 页面直接运行不受影响
        response = await client.post("/api/runs", json={
            "request_id": "nl-nomodel-3", "scene_id": "review_lab.read_document",
            "page": {"page_id": "review_lab.list",
                     "object": {"type": "review_lab.document", "id": "001",
                                "version": "1"},
                     "draft": {}},
            "delay_ms": 5})
        assert response.status_code == 202, response.text


async def test_agent_tool_failure_and_model_failure_stop_run(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # Agent 第一回合请求了角色未允许的工具 → 框架/桥接明确失败，不静默继续
    await select(model, "review_lab.nl_explain", {},
                 {"tool_calls": [{"name": "review_lab__digest_documents",
                                  "arguments": {}}]})
    run_id = await send_route(client, session, "nl-agentfail-1", "解释资料")
    run = await wait_run(client, run_id, {"failed"})
    assert run["action"] is None
    # Agent 第二回合模型 5xx → 运行明确失败
    await select(model, "review_lab.nl_explain", {},
                 {"tool_calls": [{"name": "review_lab__read_document",
                                  "arguments": {"id": "001"}}]},
                 {"http_error": 500})
    run_id = await send_route(client, session, "nl-agentfail-2", "解释资料")
    run = await wait_run(client, run_id, {"failed"})
    assert "不可用" in run["error"] or "失败" in run["error"]
