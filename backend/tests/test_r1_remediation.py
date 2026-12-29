"""CF-WO-004 R1 整改回归：继续状态找回与会话保护、Agent 任务输入、工具交集。

R1-01/F01：页面找回覆盖 continuation_ready/continuation_running 及后续未完成
  终态；会话存在在执行继续时拒绝删除并明确提示，终态放行且记录可找回。
R1-02/F02：领域传入的任务输入进入角色的实际模型消息并如实影响输出。
R1-03/F03：绑定给模型的工具集 = 场景声明 ∩ 角色允许集；允许工具真实可用，
  未允许工具明确拒绝。
屏障与注入只用于确定性构造状态，不推断真实频率；不连接真实模型。
"""

from __future__ import annotations

import json

from conftest import client_for, login, new_session
from foundation import agents as agents_mod
from foundation.agents import SyntheticChatModel
from test_continuation import (decide, patch_continuation, propose_agent,
                               wait_status)
from test_page_direct import DOC, page_run


async def activity(client, object_id="001"):
    response = await client.get("/api/pages/review_lab.document/runs",
                                params={"object_type": "review_lab.document",
                                        "object_id": object_id})
    assert response.status_code == 200, response.text
    return response.json()["runs"]


async def page_propose(client, request_id, draft_note="页面直接 Agent 草稿", version="1"):
    response = await page_run(client, request_id, "review_lab.review_note_agent",
                              "review_lab.document",
                              {**DOC, "version": version}, {"note": draft_note})
    run = await wait_status(client, response["id"], {"waiting_action"})
    return run


# --------------------------------------------------------------- R1-01/F01

async def test_page_activity_covers_continuation_states(pair):
    """页面直接运行 + Chat 两条入口：待继续/进行中出现于在途事项；后续失败/
    中断/不可用与完成项在最近记录中按业务已保存/后续未完成可区分。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    # 完成项（继续正常完成）：最近完成中可见
    doc1 = (await alice.get("/api/business/documents/001")).json()
    done = await page_propose(alice, "r1-act-done", version=doc1["version"])
    await decide(alice, done["action"]["id"])
    await wait_status(alice, done["id"], {"succeeded"})
    # 可待继续（test_hold 屏障）：在途事项中可找回
    doc2 = (await alice.get("/api/business/documents/001")).json()
    held = await page_propose(alice, "r1-act-ready", version=doc2["version"])
    await patch_continuation(pair["apps"][0], held["id"], input={"document_id": "001",
                                                                 "test_hold": True})
    await decide(alice, held["action"]["id"])
    attention = await activity(alice)
    by_id = {item["id"]: item for item in attention}
    assert held["id"] in by_id and by_id[held["id"]]["status"] == "continuation_ready", \
        "已确认尚未开始的继续应在原页面在途事项中找回"
    assert by_id[held["id"]]["action"]["status"] == "committed"
    # 进行中（延迟注入）：在途事项中可找回
    doc3 = (await alice.get("/api/business/documents/001")).json()
    running = await page_propose(alice, "r1-act-running", version=doc3["version"])
    await patch_continuation(pair["apps"][0], running["id"],
                             input={"document_id": "001", "test_delay_ms": 900})
    await decide(alice, running["action"]["id"])
    await wait_status(alice, running["id"], {"continuation_running"}, timeout=5.0)
    attention2 = await activity(alice)
    assert any(item["id"] == running["id"]
               and item["status"] == "continuation_running" for item in attention2), \
        "在执行继续应在原页面在途事项中找回"
    # 后续失败（注入）：最近完成中按"业务已保存/后续未完成"可区分
    doc4 = (await alice.get("/api/business/documents/001")).json()
    failing = await page_propose(alice, "r1-act-failed", version=doc4["version"])
    await patch_continuation(pair["apps"][0], failing["id"],
                             input={"document_id": "001", "test_error": True})
    await decide(alice, failing["action"]["id"])
    await wait_status(alice, failing["id"], {"continuation_failed"})
    # 处理器不可用（注入）：同样在最近完成中可见
    doc5 = (await alice.get("/api/business/documents/001")).json()
    broken = await page_propose(alice, "r1-act-unavailable", version=doc5["version"])
    await patch_continuation(pair["apps"][0], broken["id"],
                             handler="review_lab.no_such_handler")
    await decide(alice, broken["action"]["id"])
    await wait_status(alice, broken["id"], {"continuation_unavailable"})
    # 释放屏障后完成：状态分类与业务事实
    await alice.post(f"/api/test/runs/{held['id']}/release")
    await wait_status(alice, held["id"], {"succeeded"})
    final = await activity(alice)
    by_id = {item["id"]: item for item in final}
    assert by_id[done["id"]]["status"] == "succeeded"
    assert by_id[held["id"]]["status"] == "succeeded"
    assert by_id[failing["id"]]["status"] == "continuation_failed"
    assert by_id[broken["id"]]["status"] == "continuation_unavailable"
    assert "后续未完成" not in (by_id[failing["id"]].get("result") or {}).get("display", "")
    assert by_id[failing["id"]]["result"] is None
    assert by_id[failing["id"]]["error"], "失败项保留可理解原因"
    # 业务事项各自保存（v1→v6 逐一推进，确认语义不变）
    doc_end = (await alice.get("/api/business/documents/001")).json()
    assert doc_end["version"] == "6"
    # 其他用户看不到该页面的进行/失败事项
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as bob:
        await login(bob, "bob")
        bob_runs = await activity(bob)
        assert bob_runs == []


async def test_session_delete_blocked_while_continuing(pair):
    """会话存在尚未开始或正在执行的继续步骤时拒绝删除并明确提示；
    处理完成后放行；后续失败/中断终态可删除，相关记录仍能从原页面找回。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    # 尚未开始（test_hold）
    session = await new_session(alice, "继续保护-待继续")
    held = await propose_agent(alice, session, "r1-del-ready",
                               draft={"note": "保护草稿一"})
    await patch_continuation(pair["apps"][0], held["id"], input={"document_id": "001",
                                                                 "test_hold": True})
    await decide(alice, held["action"]["id"])
    blocked = await alice.delete(f"/api/sessions/{session}")
    assert blocked.status_code == 409, blocked.text
    assert "确认后继续" in blocked.json()["detail"], blocked.json()["detail"]
    # 进行中（先释放，再加延迟的另一个）
    await alice.post(f"/api/test/runs/{held['id']}/release")
    await wait_status(alice, held["id"], {"succeeded"})
    session2 = await new_session(alice, "继续保护-进行中")
    doc2 = (await alice.get("/api/business/documents/001")).json()
    running = await propose_agent(alice, session2, "r1-del-running",
                                  object_ref={**DOC, "version": doc2["version"]},
                                  draft={"note": "保护草稿二"})
    await patch_continuation(pair["apps"][0], running["id"],
                             input={"document_id": "001", "test_delay_ms": 900})
    await decide(alice, running["action"]["id"])
    await wait_status(alice, running["id"], {"continuation_running"}, timeout=5.0)
    blocked2 = await alice.delete(f"/api/sessions/{session2}")
    assert blocked2.status_code == 409 and "确认后继续" in blocked2.json()["detail"]
    await wait_status(alice, running["id"], {"succeeded"})
    assert (await alice.delete(f"/api/sessions/{session}")).status_code == 200
    assert (await alice.delete(f"/api/sessions/{session2}")).status_code == 200
    # 后续失败终态：可删除；删除后运行仍能从原页面找回（记录不丢）
    session3 = await new_session(alice, "继续保护-失败")
    doc3 = (await alice.get("/api/business/documents/001")).json()
    failing = await propose_agent(alice, session3, "r1-del-failed",
                                  object_ref={**DOC, "version": doc3["version"]},
                                  draft={"note": "保护草稿三"})
    await patch_continuation(pair["apps"][0], failing["id"],
                             input={"document_id": "001", "test_error": True})
    await decide(alice, failing["action"]["id"])
    await wait_status(alice, failing["id"], {"continuation_failed"})
    assert (await alice.delete(f"/api/sessions/{session3}")).status_code == 200, \
        "后续失败的终态沿用现有可删除语义"
    found = await activity(alice)
    assert any(item["id"] == failing["id"]
               and item["status"] == "continuation_failed" for item in found), \
        "删除会话后，后续未完成记录仍能从原页面找回"


# --------------------------------------------------------------- R1-02/F02

async def test_domain_goal_input_reaches_model_and_output(pair):
    """两份不同的领域任务输入：真实框架的模型消息各自包含原样输入，替身如实回显
    并区分输出（不经臆造转换，不声称自然语言理解）。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    captured = []
    original_generate = SyntheticChatModel._generate

    def spy(self, messages, stop=None, run_manager=None, **kwargs):
        captured.append([getattr(m, "content", "") for m in messages])
        return original_generate(self, messages, stop=stop,
                                 run_manager=run_manager, **kwargs)

    SyntheticChatModel._generate = spy
    try:
        session = await new_session(alice)
        run_id = await propose_agent(alice, session, "r2-input-a",
                                     draft={"note": "任务输入甲AAA"})
        run_id2 = await propose_agent(alice, session, "r2-input-b",
                                      object_ref={**DOC, "version": "1"},
                                      draft={"note": "任务输入乙"})
    finally:
        SyntheticChatModel._generate = original_generate
    assert len(captured) >= 1
    first_human = json.loads(next(content for content in captured[0] if content))
    assert first_human["role"] == "review_lab.reviewer"
    assert first_human["input"] == {"document_id": "001", "draft_note": "任务输入甲AAA"}, \
        "领域传入的任务输入应原样进入角色的实际模型消息"
    # 两份输入分别到达且输出可区分（如实回显 + 真实工具长度不同）
    second_human = json.loads(next(
        content for call in captured[1:] for content in call
        if content and "任务输入乙" in content))
    assert second_human["input"]["draft_note"] == "任务输入乙"
    display_a = run_id["action"]["display"]
    display_b = run_id2["action"]["display"]
    assert "任务输入甲AAA" in display_a and "8 字符" in display_a
    assert "任务输入乙" in display_b and "5 字符" in display_b and "8 字符" not in display_b, \
        "输出随真实输入与工具返回区分"


# --------------------------------------------------------------- R1-03/F03

async def test_model_tool_menu_is_role_scene_intersection(pair):
    """捕获真实绑定给模型的工具集：绑定给模型的工具 = 场景声明 ∩ 角色允许；
    允许工具可真实调用，未允许的计划工具明确拒绝（执行端检查保留）。
    CF-WO-006 R1-03 后执行图为显式 StateGraph（ToolNode 承载工具集）。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    captured_tools: list[list[str]] = []
    original_tool_node = agents_mod.ToolNode

    def spy_tool_node(tools, **kwargs):
        captured_tools.append([getattr(t, "name", "") for t in tools])
        return original_tool_node(tools, **kwargs)

    agents_mod.ToolNode = spy_tool_node
    try:
        session = await new_session(alice)
        note_run = await propose_agent(alice, session, "r3-menu-note",
                                       draft={"note": "菜单草稿"})
        session2 = await new_session(alice)
        response = await alice.post(f"/api/sessions/{session2}/turns", json={
            "request_id": "r3-menu-score", "scene_id": "review_lab.suggest_score_agents",
            "prompt": "两角色菜单", "page": {"page_id": "review_lab.analysis",
                                           "object": {"type": "review_lab.report",
                                                      "id": "001", "version": "1"},
                                           "draft": {"score": 66},
                                           "draft_base_version": "1"}, "delay_ms": 10})
        assert response.status_code == 202
        score_run = await wait_status(alice, response.json()["id"], {"waiting_action"})
    finally:
        agents_mod.ToolNode = original_tool_node
    # 资料建议场景：角色拥有 read_report，但场景未声明——不向模型提供
    note_bound = captured_tools[0]
    assert set(note_bound) == {"review_lab__read_document",
                               "review_lab__check_compliance"}, note_bound
    assert "review_lab__read_report" not in note_bound, \
        "角色拥有但场景未声明的工具不得出现在模型工具菜单"
    # 分析场景的两个角色各自收窄：reviewer 只见 read_report，scorer 只见 calculate_score
    assert captured_tools[1] == ["review_lab__read_report"]
    assert captured_tools[2] == ["review_lab__calculate_score"]
    # 允许工具真实可调用（候选由真实返回形成；草稿 66 按领域规则 42→54）
    assert note_run["action"]["payload"] == {"note": "[Agent 审阅建议] 菜单草稿"}
    assert score_run["action"]["payload"] == {"score": 54}
    assert "42 → 54" in score_run["action"]["display"]


async def test_role_scene_double_check_blocks_undeclared(pair):
    """回归守卫：角色拥有但场景未声明的工具，经 call_tool 直接调用同样被拒绝。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    from test_standard_agent import replace_scene
    from conftest import new_session as make_session
    from test_standard_agent import chat_agent

    async def probe(ctx):
        # 场景只声明读取资料与合规检查；直接调用未声明的 read_report 必须被拒绝
        await ctx.call_tool("review_lab.read_report", {"id": "001"})
        return ctx.value(display="不应到达", value={})

    session = await make_session(alice)
    with replace_scene(pair["apps"][0], "review_lab.review_note_agent", probe):
        run_id = await chat_agent(alice, session, "r3-call-tool-deny",
                                  "review_lab.review_note_agent", "检测",
                                  "review_lab.document", DOC, {"note": "x"})
        run = await wait_status(alice, run_id, {"failed"})
    assert "场景未声明" in run["error"]
