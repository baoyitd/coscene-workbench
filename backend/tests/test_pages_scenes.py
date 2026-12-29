"""W04 普通页面 / W05 场景与候选 / W06 跨页与迟到 / W07 草稿与回读。"""

from __future__ import annotations

import asyncio

from conftest import INSTANCES, USERS, dsn, login, new_session, wait_run


async def _send(client, session, request_id, scene_id, prompt, page_id, object_ref, draft,
                delay_ms=10, hold=False):
    page = {"page_id": page_id, "object": object_ref, "draft": draft}
    if draft and object_ref:
        # R4-05/L01：涉及正式写入的候选要求非空草稿携带真实基础版本
        page["draft_base_version"] = object_ref["version"]
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": scene_id, "prompt": prompt,
        "page": page, "delay_ms": delay_ms, "hold_result": hold})
    assert response.status_code == 202, response.text
    return response.json()["id"]


# --------------------------------------------------------------- W04 普通页面

async def test_page_direct_save_no_chat_message(review):
    session = await new_session(review)
    before = (await review.get(f"/api/sessions/{session}")).json()
    assert before["messages"] == []
    # 普通保存（领域规则）不自动产生 Chat 消息
    saved = await review.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "1", "note": "页面直存"})
    assert saved.status_code == 200 and saved.json()["note"] == "页面直存"
    after = (await review.get(f"/api/sessions/{session}")).json()
    assert after["messages"] == [], "普通页面保存不应新增 Chat 消息"


async def test_page_direct_save_domain_rules(review):
    # 非法业务值：超长备注 → 领域规则拒绝
    too_long = await review.post("/api/domain/operations/review_lab.save_note",
                                 json={"id": "001", "version": "1", "note": "x" * 81})
    assert too_long.status_code == 422
    forbidden = await review.post("/api/domain/operations/review_lab.save_note",
                                  json={"id": "001", "version": "1", "note": "包含违禁词的备注"})
    assert forbidden.status_code == 422
    # 无权字段：携带未声明字段 → 领域规则拒绝
    extra = await review.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "1", "note": "x", "admin": True})
    assert extra.status_code == 422
    # 版本不匹配 → 领域拒绝
    stale = await review.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "9", "note": "旧版本写入"})
    assert stale.status_code == 409
    # 不存在的对象
    missing = await review.post("/api/domain/operations/review_lab.save_note",
                                json={"id": "999", "version": "1", "note": "无对象"})
    assert missing.status_code == 404
    assert (await review.get("/api/business/documents/001")).json()["note"] == "原始备注"


async def test_page_direct_denied_for_confirm_policy(pricing):
    """领域声明 save_discount 为 confirm 策略：页面直存入口必须拒绝。"""
    denied = await pricing.post("/api/domain/operations/pricing_lab.save_discount",
                                json={"id": "Q101", "version": "1", "discount": 20})
    assert denied.status_code == 403
    # direct 声明的操作允许直存，且执行共同领域规则
    reviewed = await pricing.post("/api/domain/operations/pricing_lab.mark_reviewed",
                                  json={"id": "Q101", "version": "1"})
    assert reviewed.status_code == 200 and reviewed.json()["status"] == "reviewed"
    again = await pricing.post("/api/domain/operations/pricing_lab.mark_reviewed",
                               json={"id": "Q101", "version": "2"})
    assert again.status_code == 422  # 领域规则：只有草稿可标记


async def test_chat_slot_and_theme_from_manifest(pair):
    review_catalog = (await pair["clients"][0].get("/api/catalog")).json()
    pricing_catalog = (await pair["clients"][1].get("/api/catalog")).json()
    slots = {page["id"]: page["chat_slot"] for page in review_catalog["pages"]}
    assert slots["review_lab.analysis"] == "side" and slots["review_lab.list"] == "side"
    assert {page["chat_slot"] for page in pricing_catalog["pages"]} == {"side"}
    assert review_catalog["theme"]["accent"] != pricing_catalog["theme"]["accent"]


# --------------------------------------------------------------- W05 场景与候选

async def test_read_scene_on_objectless_page(pricing):
    """至少一个无选中对象的页面能执行适用的只读场景。"""
    session = await new_session(pricing)
    run_id = await _send(pricing, session, "w05-read", "pricing_lab.board_summary",
                         "汇总", "pricing_lab.board", None, {})
    run = await wait_run(pricing, run_id, {"succeeded"})
    assert run["snapshot"]["object"] is None
    assert run["result"]["value"]["count"] == 6
    assert run["action"] is None
    business = (await pricing.get("/api/business/quotes")).json()
    assert business[0]["discount"] == 10  # 只读不产生写入


async def test_read_scene_produces_no_write_or_action(review):
    session = await new_session(review)
    run_id = await _send(review, session, "w05-onlyread", "review_lab.read_document", "读",
                         "review_lab.list",
                         {"type": "review_lab.document", "id": "001", "version": "1"}, {})
    run = await wait_run(review, run_id, {"succeeded"})
    assert run["action"] is None
    assert run["result"]["value"]["compliance"]["passed"] is True
    assert (await review.get("/api/business/documents/001")).json()["version"] == "1"


async def test_failing_step_stops_downstream(review):
    """候选场景调用已注册只读/计算步骤；步骤失败时下游不执行。"""
    session = await new_session(review)
    run_id = await _send(review, session, "w05-fail", "review_lab.failing_demo", "失败演示",
                         "review_lab.document",
                         {"type": "review_lab.document", "id": "001", "version": "1"},
                         {"note": "触发违禁失败"})
    run = await wait_run(review, run_id, {"failed"})
    assert "合规检查未通过" in run["error"]
    steps = run["steps"]
    assert steps and steps[0]["status"] == "failed"
    assert run["action"] is None  # 没有进入候选冻结的下游
    assert (await review.get("/api/business/documents/001")).json()["note"] == "原始备注"


async def test_candidates_computed_from_inputs(pair):
    """两个领域各自的候选均依据输入计算，未确认前业务数据不变。"""
    review, pricing = pair["clients"]
    await login(review, "alice")
    await login(pricing, "alice")
    s1 = await new_session(review)
    run_id = await _send(review, s1, "w05-c1", "review_lab.suggest_note", "按草稿",
                         "review_lab.document",
                         {"type": "review_lab.document", "id": "001", "version": "1"},
                         {"note": "不同输入不同候选"})
    run = await wait_run(review, run_id, {"waiting_action"})
    assert run["action"]["payload"] == {"note": "[审阅建议] 不同输入不同候选"}
    assert "不同输入不同候选" in run["action"]["display"]
    s2 = await new_session(pricing)
    run_id2 = await _send(pricing, s2, "w05-c2", "pricing_lab.suggest_discount", "按草稿",
                          "pricing_lab.quote",
                          {"type": "pricing_lab.quote", "id": "Q101", "version": "1"},
                          {"discount": 20})
    run2 = await wait_run(pricing, run_id2, {"waiting_action"})
    assert run2["action"]["payload"] == {"discount": 20}
    assert "10% → 20%" in run2["action"]["display"]
    assert (await review.get("/api/business/documents/001")).json()["note"] == "原始备注"
    assert (await pricing.get("/api/business/quotes/Q101")).json()["discount"] == 10


async def test_scene_capabilities_exclude_write_entries(pair):
    for client in pair["clients"]:
        await login(client, "alice")
    caps = (await pair["clients"][0].get("/api/scenes/review_lab.suggest_note/capabilities")).json()
    assert caps["effect"] == "propose"
    assert "confirm_action" in caps["excluded"] and "direct_formal_write" in caps["excluded"]
    assert "review_lab.check_compliance" in caps["tools"]
    caps2 = (await pair["clients"][1].get("/api/scenes/pricing_lab.suggest_discount/capabilities")).json()
    assert caps2["excluded"] == caps["excluded"]


async def test_invalid_scene_inputs_fail_clearly(review):
    session = await new_session(review)
    # 页面与场景声明不匹配
    wrong_page = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "bad-1", "scene_id": "review_lab.suggest_score", "prompt": "错页",
        "page": {"page_id": "review_lab.list",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {}}, "delay_ms": 10})
    assert wrong_page.status_code == 422
    # 对象类型与页面不匹配
    wrong_type = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "bad-2", "scene_id": "review_lab.suggest_note", "prompt": "错对象",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.report", "id": "001", "version": "1"},
                 "draft": {"note": "x"}}, "delay_ms": 10})
    assert wrong_type.status_code == 422
    # 草稿字段不在白名单
    bad_draft = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "bad-3", "scene_id": "review_lab.suggest_note", "prompt": "越权草稿",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                 "draft": {"secret": "x"}}, "delay_ms": 10})
    assert bad_draft.status_code == 422


# --------------------------------------------------------------- W06 跨页与迟到

async def test_cross_page_interleaved_completion(review):
    """同一会话在页面 A 发起挂起运行，切到 B 页发起另一运行：B 先完成、A 后完成；
    两者关联原页面/对象；B 的受理历史不包含后来才出现的 A 回复。"""
    session = await new_session(review)
    run_a = await _send(review, session, "w06-a", "review_lab.suggest_note", "页面 A",
                        "review_lab.document",
                        {"type": "review_lab.document", "id": "001", "version": "1"},
                        {"note": "A 页草稿"}, delay_ms=10, hold=True)
    run_b = await _send(review, session, "w06-b", "review_lab.suggest_score", "页面 B",
                        "review_lab.analysis",
                        {"type": "review_lab.report", "id": "001", "version": "1"},
                        {"score": 88}, delay_ms=10)
    done_b = await wait_run(review, run_b, {"waiting_action"})
    assert (await review.get(f"/api/runs/{run_a}")).json()["status"] == "accepted"
    await review.post(f"/api/test/runs/{run_a}/release")
    done_a = await wait_run(review, run_a, {"waiting_action"})
    # 关联原页面和对象
    assert done_a["page_id"] == "review_lab.document"
    assert done_a["snapshot"]["object"]["id"] == "001" and done_a["snapshot"]["object"]["type"] == "review_lab.document"
    assert done_b["page_id"] == "review_lab.analysis"
    assert done_b["snapshot"]["object"]["type"] == "review_lab.report"
    # B 的受理历史截点在 A 完成之前：不包含后来才出现的 A 助手回复
    messages = (await review.get(f"/api/sessions/{session}")).json()["messages"]
    a_assistant = [m for m in messages if m["run_id"] == run_a and m["role"] == "assistant"][0]
    assert done_b["history_cut"] < a_assistant["seq"]
    assert done_a["history_cut"] < done_b["history_cut"]  # A 先受理，截点更早
    # 迟到结果仍在原会话且保留来源
    assert a_assistant["page_id"] == "review_lab.document"
    assert any(m["run_id"] == run_b and m["role"] == "assistant" for m in messages)


async def test_late_result_never_writes_other_session(review):
    """切会话后迟到结果也不写入新会话。"""
    s1 = await new_session(review, "一会话")
    s2 = await new_session(review, "二会话")
    run_a = await _send(review, s1, "w06-late", "review_lab.read_document", "慢结果",
                        "review_lab.list",
                        {"type": "review_lab.document", "id": "001", "version": "1"}, {},
                        delay_ms=10, hold=True)
    await review.post(f"/api/test/runs/{run_a}/release")
    done = await wait_run(review, run_a, {"succeeded"})
    s1_view = (await review.get(f"/api/sessions/{s1}")).json()
    s2_view = (await review.get(f"/api/sessions/{s2}")).json()
    assert any(m["run_id"] == run_a and m["role"] == "assistant" for m in s1_view["messages"])
    assert not any(m["run_id"] == run_a for m in s2_view["messages"])
    assert s2_view["messages"] == []
    assert done["conversation_id"] == s1


# --------------------------------------------------------------- W07 草稿与回读

async def test_draft_frozen_unsaved_and_readback(review):
    """草稿 D1 在发送时被固定且标明未保存；确认 D1 后正式数据是经领域保存的 D1；
    页面从领域服务回读，未保存草稿 D2 不会被悄悄覆盖。"""
    session = await new_session(review)
    run_id = await _send(review, session, "w07-1", "review_lab.suggest_note", "D1",
                         "review_lab.document",
                         {"type": "review_lab.document", "id": "001", "version": "1"},
                         {"note": "草稿 D1"})
    run = await wait_run(review, run_id, {"waiting_action"})
    assert run["snapshot"]["draft"] == {"note": "草稿 D1"}
    assert run["action"]["payload"] == {"note": "[审阅建议] 草稿 D1"}
    messages = (await review.get(f"/api/sessions/{session}")).json()["messages"]
    assistant = [m for m in messages if m["role"] == "assistant"][-1]
    assert "未保存" in assistant["content"]
    # 用户继续编辑 D2（不改请求），再确认 D1：保存的是 D1，D2 不被覆盖
    outcome = await review.post(f"/api/actions/{run['action']['id']}/decision",
                                json={"decision": "confirm"})
    assert outcome.status_code == 200
    formal = (await review.get("/api/business/documents/001")).json()
    assert formal["note"] == "[审阅建议] 草稿 D1" and formal["version"] == "2"
    # 旧版本草稿/候选不能覆盖新事实：再次确认 → 重放，不能产生第二次写入
    replay = await review.post(f"/api/actions/{run['action']['id']}/decision",
                               json={"decision": "confirm"})
    assert replay.json()["replayed"] is True
    assert (await review.get("/api/business/documents/001")).json()["version"] == "2"


async def test_stale_draft_candidate_cannot_overwrite(review):
    """版本已变的旧草稿/候选不能覆盖新事实。"""
    session = await new_session(review)
    run_id = await _send(review, session, "w07-2", "review_lab.suggest_note", "旧草稿",
                         "review_lab.document",
                         {"type": "review_lab.document", "id": "001", "version": "1"},
                         {"note": "旧草稿 D1"})
    run = await wait_run(review, run_id, {"waiting_action"})
    # 另一路径先把版本推进到 2
    direct = await review.post("/api/domain/operations/review_lab.save_note",
                               json={"id": "001", "version": "1", "note": "新事实"})
    assert direct.status_code == 200
    confirm = await review.post(f"/api/actions/{run['action']['id']}/decision",
                                json={"decision": "confirm"})
    assert confirm.status_code == 409
    action = (await review.get(f"/api/actions/{run['action']['id']}")).json()
    assert action["status"] == "stale"
    assert (await review.get("/api/business/documents/001")).json()["note"] == "新事实"
