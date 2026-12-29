"""CF-WO-004 W01：标准 Agent（真实 LangChain Agent＋LangGraph＋本地确定性替身）。

验证真实框架路径：模型发出允许工具调用，工具经 SceneContext 真实返回并影响
结果；单角色与领域代码顺序两角色；次数上限、未知/未声明工具、工具失败时明确
停止，不静默继续、不伪称成功。模型为本地确定性替身，不连接真实模型。
"""

from __future__ import annotations

from contextlib import contextmanager

from conftest import client_for, login, new_session, wait_run
from test_page_direct import DOC, REPORT


async def chat_agent(client, session, request_id, scene, prompt, page_id,
                     object_ref, draft, delay_ms=10):
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": scene, "prompt": prompt,
        "page": {"page_id": page_id, "object": object_ref, "draft": draft,
                 "draft_base_version": object_ref["version"]},
        "delay_ms": delay_ms})
    assert response.status_code == 202, response.text
    return response.json()["id"]


@contextmanager
def replace_scene(app, scene_id: str, replacement):
    """测试替身：把指定场景的领域实现替换为探测代码（验证 Agent 配套负向路径）。"""
    domain = app.state.domain
    original = domain.run

    async def run(sid, ctx):
        if sid == scene_id:
            return await replacement(ctx)
        return await original(sid, ctx)

    domain.run = run
    try:
        yield
    finally:
        del domain.run


async def test_single_role_agent_tools_affect_result(review):
    """单角色 Agent：真实读取资料与合规检查，返回值影响候选展示与内容；
    步骤记录含真实工具输入输出与角色记录；不同输入得到不同候选。"""
    session = await new_session(review, "Agent 单角色")
    run_id = await chat_agent(review, session, "ag-s1", "review_lab.review_note_agent",
                              "Agent 建议一", "review_lab.document", DOC,
                              {"note": "第一份草稿"})
    run = await wait_run(review, run_id, {"waiting_action"})
    steps = run["steps"]
    tool_steps = [s for s in steps if s.get("tool")]
    agent_steps = [s for s in steps if s.get("agent") or s.get("agent_model")]
    assert {s["tool"] for s in tool_steps} == {"review_lab.read_document",
                                               "review_lab.check_compliance"}
    assert all(s["status"] == "succeeded" for s in tool_steps)
    read_step = next(s for s in tool_steps if s["tool"] == "review_lab.read_document")
    assert read_step["input"] == {"id": "001"}
    assert read_step["output"]["title"] == "合成资料 A"
    check_step = next(s for s in tool_steps if s["tool"] == "review_lab.check_compliance")
    assert check_step["input"] == {"note": "第一份草稿"}
    assert check_step["output"]["passed"] is True and check_step["output"]["length"] == 5
    assert any(s.get("agent") == "review_lab.reviewer" and s["status"] == "succeeded"
               for s in agent_steps), "角色调用有步骤记录"
    assert any("cf-synthetic" in str(s.get("agent_model", "")) for s in agent_steps), \
        "步骤明确标注本地替身而非真实模型"
    # 候选内容由工具返回值决定（真实标题与合规长度进入展示）
    display = run["action"]["display"]
    assert "合成资料 A" in display and "5 字符" in display and "第一份草稿" in display
    assert run["action"]["payload"] == {"note": "[Agent 审阅建议] 第一份草稿"}
    assert run["continuation"]["handler"] == "review_lab.after_note_save"
    # 不同输入：候选不同（替身如实汇总，不是写死文案）
    run_id2 = await chat_agent(review, session, "ag-s2", "review_lab.review_note_agent",
                               "Agent 建议二", "review_lab.document", DOC,
                               {"note": "完全不同的草稿内容"})
    run2 = await wait_run(review, run_id2, {"waiting_action"})
    assert run2["action"]["payload"] == {"note": "[Agent 审阅建议] 完全不同的草稿内容"}
    assert run2["action"]["display"] != display


async def test_two_roles_called_in_domain_order(review):
    """领域代码顺序调用两个角色：审阅角色读取报告 → 计算角色按真实返回计算；
    候选分数来自真实工具结果，步骤顺序可追踪。"""
    session = await new_session(review, "Agent 两角色")
    run_id = await chat_agent(review, session, "ag-m1", "review_lab.suggest_score_agents",
                              "两角色建议", "review_lab.analysis", REPORT, {"score": 88})
    run = await wait_run(review, run_id, {"waiting_action"})
    steps = run["steps"]
    agent_records = [s for s in steps if s.get("agent")]
    assert [s["agent"] for s in agent_records] == ["review_lab.reviewer", "review_lab.scorer"]
    assert all(s["status"] == "succeeded" for s in agent_records)
    # 审阅角色真实读取报告 001（score 42）；计算角色按草稿 88 计算：round(0.5*42+0.5*88)=65
    assert run["action"]["payload"] == {"score": 65}
    assert "42 → 65" in run["action"]["display"]
    assert run["continuation"]["handler"] == "review_lab.after_score_save"
    tool_ids = [s["tool"] for s in steps if s.get("tool")]
    assert tool_ids.index("review_lab.read_report") < tool_ids.index("review_lab.calculate_score")


async def test_agent_capabilities_exclude_write_entries(review):
    """场景能力清单：Agent 场景也只有声明工具与提案入口，无确认/正式写入。"""
    caps = (await review.get("/api/scenes/review_lab.review_note_agent/capabilities")).json()
    assert caps["effect"] == "propose"
    assert "confirm_action" in caps["excluded"] and "direct_formal_write" in caps["excluded"]
    assert set(caps["tools"]) == {"review_lab.read_document", "review_lab.check_compliance"}
    caps2 = (await review.get("/api/scenes/review_lab.suggest_score_agents/capabilities")).json()
    assert caps2["excluded"] == caps["excluded"]


async def test_agent_tool_failure_stops_downstream(review):
    """工具失败（合规检查未通过）：Agent 明确失败、下游不生成候选、业务不变。"""
    session = await new_session(review, "Agent 失败停止")
    run_id = await chat_agent(review, session, "ag-f1", "review_lab.review_note_agent",
                              "不合规草稿", "review_lab.document", DOC,
                              {"note": "包含违禁词的草稿"})
    run = await wait_run(review, run_id, {"failed"})
    assert "合规检查未通过" in run["error"]
    steps = run["steps"]
    agent_record = next(s for s in steps if s.get("agent") == "review_lab.reviewer")
    assert agent_record["status"] == "failed" and "合规检查未通过" in agent_record["error"]
    assert run["action"] is None and run["continuation"] is None
    assert (await review.get("/api/business/documents/001")).json()["version"] == "1"


async def test_agent_negative_paths_via_double(pair):
    """负向路径（探测替身替换场景实现）：
    未注册角色、角色未声明工具、场景未声明工具、超过次数上限——均明确失败。"""
    alice = pair["clients"][0]
    await login(alice, "alice")

    async def expect_failed(ctx_call, marker, request_id):
        async def probe(ctx):
            await ctx_call(ctx)
            return ctx.value(display="不应到达", value={})

        session = await new_session(alice)
        with replace_scene(pair["apps"][0], "review_lab.read_document", probe):
            run_id = await chat_agent(alice, session, request_id,
                                      "review_lab.read_document", "探测",
                                      "review_lab.list", DOC, {})
            # 探测替换必须覆盖到场景真实执行（延迟受理在后台完成）
            run = await wait_run(alice, run_id, {"failed"})
        assert marker in run["error"], (marker, run["error"])
        return run

    await expect_failed(lambda ctx: ctx.run_agent("review_lab.no_such_role", {}),
                        "未注册的角色", "ag-n1")
    await expect_failed(
        lambda ctx: ctx.run_agent("review_lab.reviewer", {
            "tool_calls": [{"tool": "review_lab.digest_documents", "args": {}}]}),
        "计划调用了角色未声明的工具", "ag-n2")
    await expect_failed(
        lambda ctx: ctx.run_agent("review_lab.scorer", {
            "tool_calls": [{"tool": "review_lab.calculate_score",
                            "args": {"current": 1, "draft": 2}}]}),
        "计划调用了场景未声明的工具", "ag-n3")

    async def over_limit(ctx):
        # check_compliance 同时属于角色与场景声明——能到达次数上限检查
        await ctx.run_agent("review_lab.reviewer", {
            "tool_calls": [{"tool": "review_lab.check_compliance",
                            "args": {"note": "ok"}}] * 9})
        return ctx.value(display="不应到达", value={})

    session = await new_session(alice)
    with replace_scene(pair["apps"][0], "review_lab.read_document", over_limit):
        run_id = await chat_agent(alice, session, "ag-n4", "review_lab.read_document",
                                  "超限", "review_lab.list", DOC, {})
        run = await wait_run(alice, run_id, {"failed"})
    assert "超过上限" in run["error"] and "8" in run["error"]
    # 失败运行没有产生候选或写入
    assert (await alice.get("/api/business/documents/001")).json()["version"] == "1"


async def test_old_code_scenes_unchanged(review):
    """原普通代码场景语义不变：无继续步骤，确认后直接 succeeded。"""
    session = await new_session(review)
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "ag-old-1", "scene_id": "review_lab.suggest_note", "prompt": "旧场景",
        "page": {"page_id": "review_lab.document", "object": DOC,
                 "draft": {"note": "旧路径草稿"}, "draft_base_version": "1"}, "delay_ms": 10})
    run = await wait_run(review, response.json()["id"], {"waiting_action"})
    assert run["continuation"] is None
    decided = await review.post(f"/api/actions/{run['action']['id']}/decision",
                                json={"decision": "confirm"})
    assert decided.status_code == 200
    final = (await review.get(f"/api/runs/{run['id']}")).json()
    assert final["status"] == "succeeded", "无继续步骤的旧场景确认后直接完成"
    assert (await review.get("/api/business/documents/001")).json()["version"] == "2"
