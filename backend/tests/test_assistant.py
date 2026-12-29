"""CF-WO-011 W02/W03：工作助手（自然多轮对话入口，foundation.assist）端到端检查。

- 助手在页面声明的只读/计算步骤内真实调用工具后回答：协议替身默认确定性行为
  （规则匹配，非自然语言理解）驱动完整工具回合；工具结果真实进入模型输入并
  影响最终回答（替身捕获为证）。
- 正式修改只经宿主伪工具 select_scene：菜单外选择、授权变化与完整受理校验与
  路由同一规则；候选仍走公共人工确认，确认前零写入。
- 多轮：同会话后续请求的模型输入包含此前问答（截点前历史，带来源）。
- 模型未配置/故障：请求明确失败并如实告知；普通页面与代码场景不受影响。
- 报价领域（第二合成领域）同样具备助手与模型场景路径。
"""

from __future__ import annotations

import json

import pytest

from conftest import (INSTANCES, captured_model_requests, client_for,
                      create_instance_app, doc_snapshot, dsn, login, new_session,
                      wait_run, USERS)

ASSIST = "foundation.assist"


async def send_assist(client, session: str, request_id: str, prompt: str,
                      page: dict | None = None, delay_ms: int = 5):
    body = {"request_id": request_id, "scene_id": ASSIST, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms}
    response = await client.post(f"/api/sessions/{session}/turns", json=body)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def quote_snapshot(discount: int = 12, version: str = "1") -> dict:
    return {"page_id": "pricing_lab.quote",
            "object": {"type": "pricing_lab.quote", "id": "Q101", "version": version},
            "draft": {"discount": discount}, "draft_base_version": version}


async def script(model, items: list[dict]):
    response = await model["client"].post("/test/script", json=items)
    assert response.status_code == 200, response.text


async def test_assist_answer_uses_declared_tools(review_model_env):
    """默认（无脚本）助手流程：真实调用页面声明的只读步骤，工具结果进入回答。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    run_id = await send_assist(client, session, "assist-answer-1", "当前资料情况怎么样")
    run = await wait_run(client, run_id, {"succeeded"})
    assert run["scene_id"] == ASSIST
    display = run["result"]["display"]
    # 工具真实回包进入回答（替身确定性回显；id=001 来自当前对象快照）
    assert "原始备注" in display and "review_lab__read_document" in display
    assert run["action"] is None
    # 步骤：助手记录 + 两个真实工具调用（只读/计算）
    assist_step = next(s for s in run["steps"] if s.get("assist") == ASSIST)
    assert assist_step["decision"]["kind"] == "answer"
    assert assist_step["model"]["api_key"] in {"none", "configured"}
    assert "api_key_env" not in json.dumps(assist_step)  # 凭据引用不下发留痕内容
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert {s["tool"] for s in tool_steps} == {"review_lab.read_document",
                                               "review_lab.check_compliance"}
    assert all(s["status"] == "succeeded" for s in tool_steps)
    # 协议证据：三轮请求（两个工具回合 + 最终回答）；系统消息含助手标记与菜单，
    # 工具定义只含页面声明的只读/计算步骤与 select_scene；对象与数值进入请求
    captured = await captured_model_requests(model)
    assert len(captured) == 3
    first = captured[0]["payload"]
    system = first["messages"][0]
    assert system["role"] == "system"
    assert "CF_WORKBENCH_ASSISTANT" in system["content"]
    assert "nl_propose_note" in system["content"]          # 菜单随系统说明下发
    assert "failing_demo" not in system["content"]          # 显式排除场景不在菜单
    tool_names = [t["function"]["name"] for t in first.get("tools", [])]
    assert set(tool_names) == {"review_lab__read_document",
                               "review_lab__check_compliance", "select_scene"}
    read_spec = next(t for t in first["tools"]
                     if t["function"]["name"] == "review_lab__read_document")
    assert read_spec["function"]["parameters"]["required"] == ["id"]
    request_text = json.dumps(first["messages"], ensure_ascii=False)
    assert "001" in request_text and "原始备注" in request_text  # 对象事实进入模型输入
    # 第二轮携带工具回包（tool 角色），第三轮含两个工具回包
    assert "tool" in [m["role"] for m in captured[1]["payload"]["messages"]]
    assert [m["role"] for m in captured[2]["payload"]["messages"]].count("tool") == 2
    # 会话消息：回答持久化且带来源
    conversation = await client.get(f"/api/sessions/{session}")
    messages = conversation.json()["messages"]
    assert messages[-1]["role"] == "assistant" and "原始备注" in messages[-1]["content"]
    assert messages[-1]["page_id"] == "review_lab.document"
    # 正式数据未被助手修改
    document = await client.get("/api/business/documents/001")
    assert document.json()["note"] == "原始备注"


async def test_assist_multiturn_history(review_model_env):
    """同会话多轮：后续请求的模型输入包含此前问题与回答（截点前、带来源）。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    await script(model, [{"content": "请问你想了解备注内容还是评分情况？"}])
    run1 = await send_assist(client, session, "assist-multi-1", "帮我看看这份资料")
    run1 = await wait_run(client, run1, {"succeeded"})
    assert "备注内容还是评分情况" in run1["result"]["display"]
    assert run1["action"] is None  # 追问/澄清不产生候选与写入
    await script(model, [{"content": "资料 001 的备注为「原始备注」，合规检查通过。"}])
    run2 = await send_assist(client, session, "assist-multi-2", "备注内容")
    run2 = await wait_run(client, run2, {"succeeded"})
    captured = await captured_model_requests(model)
    second = json.dumps(captured[-1]["payload"]["messages"], ensure_ascii=False)
    assert "帮我看看这份资料" in second and "备注内容还是评分情况" in second
    assert "[来源:" in second  # 历史带来源标记进入模型输入


async def test_assist_select_scene_candidate_confirm(review_model_env):
    """模型经 select_scene 形成候选：确认前零写入，确认后领域回读，说明可追。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    before = (await client.get("/api/business/documents/001")).json()
    # CF-WO-012 W01：说明文字与选择在同一条消息（选择记录后不再有第二次请求）
    await script(model, [
        {"tool_calls": [{"name": "select_scene",
                         "arguments": {"scene_id": "review_lab.nl_propose_note",
                                       "params": {}}}],
         "content": "建议把备注改为「[审阅建议] 需要复核」，形成候选后仍需你确认。"}])
    run_id = await send_assist(client, session, "assist-select-1", "按草稿形成修改候选")
    run = await wait_run(client, run_id, {"waiting_action"})
    assert run["scene_id"] == "review_lab.nl_propose_note"  # 运行归属所选场景
    action = run["action"]
    assert action["status"] == "pending"
    assert action["payload"]["note"] == "[审阅建议] 需要复核"
    unchanged = (await client.get("/api/business/documents/001")).json()
    assert unchanged["note"] == before["note"] and unchanged["version"] == before["version"]
    # 助手记录：select_scene 选择经服务端校验（模型说明原文仅作证据留存）
    assist_step = next(s for s in run["steps"] if s.get("assist") == ASSIST)
    assert assist_step["decision"]["kind"] == "select"
    assert assist_step["decision"]["scene_id"] == "review_lab.nl_propose_note"
    assert assist_step["decision"]["params"] == {}
    host_steps = [s for s in run["steps"] if s.get("host_tool") == "select_scene"]
    assert len(host_steps) == 1 and host_steps[0]["status"] == "recorded"
    conversation = await client.get(f"/api/sessions/{session}")
    last = conversation.json()["messages"][-1]["content"]
    assert "资料建议（按工作请求）" in last and "未保存，待确认" in last
    # CF-WO-011 R1（F02）：模型说明原文不并入候选消息（保留为运行证据）
    assert "建议把备注改为" not in last
    assert assist_step["decision"]["preamble_preview"].startswith("建议把备注改为")
    # 人工确认 → 领域规则保存并可回读
    decision = await client.post(f"/api/actions/{action['id']}/decision",
                                 json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    saved = (await client.get("/api/business/documents/001")).json()
    assert saved["note"] == "[审阅建议] 需要复核" and saved["version"] != before["version"]


async def test_assist_select_outside_menu_rejected(review_model_env):
    """菜单外（显式排除的演示场景）选择被服务端拒绝：无候选、无写入、明确失败。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    before = (await client.get("/api/business/documents/001")).json()
    await script(model, [
        {"tool_calls": [{"name": "select_scene",
                         "arguments": {"scene_id": "review_lab.failing_demo",
                                       "params": {}}}],
         "content": "已按你的要求选择。"}])
    run_id = await send_assist(client, session, "assist-bad-1", "执行演示场景")
    run = await wait_run(client, run_id, {"failed"})
    assert "菜单外" in run["error"] or "未授权" in run["error"]
    assert run["action"] is None
    unchanged = (await client.get("/api/business/documents/001")).json()
    assert unchanged == before


async def test_assist_model_unconfigured_fails_clearly(db_names):
    """模型未配置：助手请求明确失败（503），普通页面保存与代码场景不受影响。"""
    import os
    os.environ.pop("CF_MODEL_DEFAULT_URL", None)
    name = db_names()
    instance, root = INSTANCES[0]
    # 去掉可信端点（环境变量与配置基址都为空）→ 资源未配置
    binding = instance.models["default"].model_copy(update={"base_url": None})
    instance = instance.model_copy(update={"models": {"default": binding}})
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        client = await client_for(app)
        await login(client, "alice")
        session = await new_session(client)
        response = await client.post(f"/api/sessions/{session}/turns", json={
            "request_id": "assist-nomodel-1", "scene_id": ASSIST,
            "prompt": "解释一下", "page": doc_snapshot(), "delay_ms": 1})
        assert response.status_code == 503
        assert "模型资源" in response.text and "未配置" in response.text
        # 普通页面保存不受影响
        saved = await client.post("/api/domain/operations/review_lab.save_note",
                                  json={"id": "001", "version": "1", "note": "普通保存"})
        assert saved.status_code == 200, saved.text


async def test_assist_model_http_error_visible(review_model_env):
    """模型 5xx：请求明确失败并如实告知，不假装成功、不隐式重试。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    await script(model, [{"http_error": 500}])
    run_id = await send_assist(client, session, "assist-err-1", "解释一下当前资料")
    run = await wait_run(client, run_id, {"failed"})
    assert "不可用" in run["error"] or "500" in run["error"]
    captured = await captured_model_requests(model)
    assert len(captured) == 1  # 不隐式重试


async def test_pricing_assist_answer_and_nl_scenes(pricing_model_env):
    """报价领域：助手默认流程真实读取报价/试算毛利；nl 场景形成受规则约束的候选。"""
    client, model = pricing_model_env["client"], pricing_model_env["model"]
    session = await new_session(client)
    # ① 助手解释：默认行为调用 read_quote + check_margin（参数取自当前对象/草稿）
    run_id = await send_assist(client, session, "p-assist-1", "当前报价毛利怎么样",
                               page=quote_snapshot())
    run = await wait_run(client, run_id, {"succeeded"})
    display = run["result"]["display"]
    assert "12000" in display and "pricing_lab__read_quote" in display
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert {s["tool"] for s in tool_steps} == {"pricing_lab.read_quote",
                                               "pricing_lab.check_margin"}
    captured = await captured_model_requests(model)
    tool_names = [t["function"]["name"] for t in captured[0]["payload"].get("tools", [])]
    assert set(tool_names) == {"pricing_lab__read_quote",
                               "pricing_lab__check_margin", "select_scene"}
    assert "Q101" in json.dumps(captured[0]["payload"]["messages"], ensure_ascii=False)
    # ② 草稿折扣试算场景（显式选择，不经模型）：如实报告且不保存
    trial = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "p-trial-1", "scene_id": "pricing_lab.nl_trial_discount",
        "prompt": "试算草稿折扣", "page": quote_snapshot(discount=20), "delay_ms": 1})
    assert trial.status_code == 202, trial.text
    trial_run = await wait_run(client, trial.json()["id"], {"succeeded"})
    assert "未保存" in trial_run["result"]["display"] and "毛利" in trial_run["result"]["display"]
    # ③ 候选场景：领域护栏下形成候选，确认前零写入、确认后回读
    before = (await client.get("/api/business/quotes/Q101")).json()
    propose = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "p-propose-1", "scene_id": "pricing_lab.nl_propose_discount",
        "prompt": "按草稿形成折扣候选", "page": quote_snapshot(discount=20), "delay_ms": 1})
    assert propose.status_code == 202, propose.text
    propose_run = await wait_run(client, propose.json()["id"], {"waiting_action"})
    action = propose_run["action"]
    assert action["payload"]["discount"] == 20
    unchanged = (await client.get("/api/business/quotes/Q101")).json()
    assert unchanged["discount"] == before["discount"]
    decision = await client.post(f"/api/actions/{action['id']}/decision",
                                 json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    saved = (await client.get("/api/business/quotes/Q101")).json()
    assert saved["discount"] == 20 and saved["version"] != before["version"]


async def test_pricing_nl_explain_scene_with_model(pricing_model_env):
    """报价 nl_explain 场景：标准 Agent 经公共模型接口真实调用工具后解释。"""
    client, model = pricing_model_env["client"], pricing_model_env["model"]
    session = await new_session(client)
    await script(model, [
        {"tool_calls": [{"name": "pricing_lab__read_quote",
                         "arguments": {"id": "Q101"}}]},
        {"tool_calls": [{"name": "pricing_lab__check_margin",
                         "arguments": {"id": "Q101"}}]},
        {"content": "报价 Q101 折后 10800 分，毛利 1800 分，无毛利风险"}])
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "p-explain-1", "scene_id": "pricing_lab.nl_explain_quote",
        "prompt": "解释当前报价", "page": quote_snapshot(), "delay_ms": 1})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"succeeded"})
    assert "毛利 1800 分" in run["result"]["display"]
    captured = await captured_model_requests(model)
    assert len(captured) == 3
    assert "tool" in [m["role"] for m in captured[1]["payload"]["messages"]]


async def test_assist_page_run_rejected(review_model_env):
    """工作助手只在 Chat 会话内可用（页面直接运行入口明确拒绝）。"""
    client = review_model_env["client"]
    response = await client.post("/api/runs", json={
        "request_id": "assist-page-1", "scene_id": ASSIST, "prompt": "解释",
        "page": doc_snapshot(), "delay_ms": 1})
    assert response.status_code == 422
    assert "Chat" in response.text
