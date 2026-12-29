"""CF-WO-011 R1：助手工具授权（F01）与意图-候选一致性（F02）定向检查。

- F01：模型经助手工具读取**另一条受限对象**时，领域处理器对实际对象执行授权
  （与业务读取/历史访问同一规则），受限内容不进入模型请求、运行结果或可见
  历史；合法当前对象读取不受影响；报价个人规则的行权限同样生效。
- F02：具体修改经受控参数/页面草稿等**可校验通道**确定；对话文本与草稿冲突
  或信息不足时领域明确说明并请用户选择（clarify，无候选、无写入）；模型的
  文字说明不再并入候选消息冒充候选（留存为运行证据）。
"""

from __future__ import annotations

import json

import psycopg
import pytest

from conftest import (captured_model_requests, client_for, create_instance_app,
                      doc_snapshot, login, new_session, sync_dsn, wait_run,
                      INSTANCES, USERS, dsn)

ASSIST = "foundation.assist"


async def send_assist(client, session: str, request_id: str, prompt: str,
                      page: dict | None = None, delay_ms: int = 1):
    body = {"request_id": request_id, "scene_id": ASSIST, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms}
    response = await client.post(f"/api/sessions/{session}/turns", json=body)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def quote_snapshot(discount: int | None = 20, version: str = "1") -> dict:
    draft = {} if discount is None else {"discount": discount}
    return {"page_id": "pricing_lab.quote",
            "object": {"type": "pricing_lab.quote", "id": "Q101", "version": version},
            "draft": draft, "draft_base_version": version}


async def script(model, items: list[dict]):
    response = await model["client"].post("/test/script", json=items)
    assert response.status_code == 200, response.text


async def select_scene(model, scene_id: str, params: dict | None = None,
                       reply: str = "已按要求形成候选。"):
    # CF-WO-012 W01：选择被记录后图立即结束，不再有第二次模型请求——说明文字
    # 与选择放在同一条消息的 content 中（真实模型"边选择边说明"的形态）。
    await script(model, [
        {"tool_calls": [{"name": "select_scene",
                         "arguments": {"scene_id": scene_id, "params": params or {}}}],
         "content": reply}])


# ---------------------------------------------------------------- F01 工具授权

async def test_assist_tool_cannot_read_restricted_other_object(review_model_env):
    """F01 复现：001 允许、002 受限；模型传入 002 时受限事实不进入模型请求。"""
    env = review_model_env
    marker = "SYNTHETIC_RESTRICTED_002_ONLY"
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET visibility='restricted', note=%s"
                   " WHERE id='002'", (marker,))
    direct = await env["client"].get("/api/business/documents/002")
    assert direct.status_code == 403  # 业务读取同样被拒绝
    await script(env["model"], [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"content": "合成探针完成"}])
    session = await new_session(env["client"])
    run_id = await send_assist(env["client"], session, "r1-f01-restricted",
                               "请读取资料 002")
    run = await wait_run(env["client"], run_id, {"failed"})
    assert "限制访问" in run["error"]
    captured = await captured_model_requests(env["model"])
    assert marker not in json.dumps(captured, ensure_ascii=False), \
        "未获授权的另一对象内容进入模型请求"
    # 运行失败如实可见，工具步骤记录失败
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert tool_steps and tool_steps[0]["status"] == "failed"
    # 受限内容不进入可见历史
    conversation = (await env["client"].get(f"/api/sessions/{session}")).json()
    assert marker not in json.dumps(conversation, ensure_ascii=False)
    # 合法当前对象随后仍能正常读取（无连带影响）
    await script(env["model"], [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "001"}}]},
        {"content": "资料 001 正常。"}])
    run2 = await wait_run(env["client"], await send_assist(
        env["client"], session, "r1-f01-allowed", "请读取资料 001"), {"succeeded"})
    assert "资料 001 正常" in run2["result"]["display"]


async def test_assist_tool_enforces_row_permission(pricing_model_env):
    """F01：报价个人规则的行权限——模型经助手读取他人规则被拒绝且不外泄。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    # alice 建一条自己的规则；bob 建一条含标记的规则
    own = await client.post("/api/domain/operations/pricing_lab.create_rule",
                            json={"channel": "甲渠道", "ceiling": 30})
    assert own.status_code == 200, own.text
    own_rule = own.json()
    bob_client = await client_for(env["app"])
    await login(bob_client, "bob", USERS["bob"])
    other = await bob_client.post(
        "/api/domain/operations/pricing_lab.create_rule",
        json={"channel": "R1MARK_他人渠道", "ceiling": 44})
    assert other.status_code == 200, other.text
    other_rule = other.json()
    await script(model, [
        {"tool_calls": [{"name": "pricing_lab__read_rule",
                         "arguments": {"id": other_rule["id"]}}]},
        {"content": "不应到达"}])
    session = await new_session(client)
    page = {"page_id": "pricing_lab.rule",
            "object": {"type": "pricing_lab.discount_rule",
                       "id": own_rule["id"], "version": own_rule["version"]},
            "draft": {}, "draft_base_version": own_rule["version"]}
    run_id = await send_assist(client, session, "r1-f01-rowperm",
                               "读取另一条规则看看", page=page)
    run = await wait_run(client, run_id, {"failed"})
    assert "规则不存在或不属于你" in run["error"]
    captured = await captured_model_requests(model)
    assert "R1MARK" not in json.dumps(captured, ensure_ascii=False), \
        "他人规则内容进入模型请求"
    # alice 读取自己的规则仍正常
    await script(model, [
        {"tool_calls": [{"name": "pricing_lab__read_rule",
                         "arguments": {"id": own_rule["id"]}}]},
        {"content": "这是你的规则。"}])
    run2 = await wait_run(client, await send_assist(
        client, session, "r1-f01-own", "读取我的规则", page=page), {"succeeded"})
    assert "这是你的规则" in run2["result"]["display"]


# ---------------------------------------------------------------- F02 意图一致性

async def test_spoken_value_conflicting_with_draft_clarifies(pricing_model_env):
    """F02 复现：对话要求 15%、页面草稿 20%——明确说明并请用户选择，不形成候选。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       reply="我会把折扣调整到 15%，请确认。")
    session = await new_session(client)
    before = (await client.get("/api/business/quotes/Q101")).json()
    run = await wait_run(client, await send_assist(
        client, session, "r1-f02-conflict", "请把折扣调整到 15% 并给我确认",
        page=quote_snapshot(discount=20)), {"succeeded"})
    assert run["action"] is None, "冲突时不得形成候选"
    display = run["result"]["display"]
    assert "15%" in display and "20%" in display and "确认" in display
    unchanged = (await client.get("/api/business/quotes/Q101")).json()
    assert unchanged == before, "冲突说明不得写入正式数据"
    # 模型说明不冒充候选：消息为领域澄清，不是"一边说 15 一边给 20"
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    last = conversation["messages"][-1]["content"]
    assert "20% 经毛利试算" not in last or "无法确定" in last
    # 同会话继续：用户把草稿改为 15% 后重试，形成 15% 候选
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="已按 15% 形成候选。")
    run2 = await wait_run(client, await send_assist(
        client, session, "r1-f02-aligned", "就以 15% 为准",
        page=quote_snapshot(discount=15)), {"waiting_action"})
    assert run2["action"]["payload"]["discount"] == 15
    # 不采用：无写入
    decision = await client.post(
        f"/api/actions/{run2['action']['id']}/decision", json={"decision": "reject"})
    assert decision.status_code == 200
    assert (await client.get("/api/business/quotes/Q101")).json() == before


async def test_param_conflicts_with_draft_clarifies(pricing_model_env):
    """F02：受控参数与页面草稿冲突——明确说明，不形成候选。"""
    env = pricing_model_env
    await select_scene(env["model"], "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="已按 15% 形成候选。")
    session = await new_session(env["client"])
    run = await wait_run(env["client"], await send_assist(
        env["client"], session, "r1-f02-param-conflict", "调整到 15%",
        page=quote_snapshot(discount=20)), {"succeeded"})
    assert run["action"] is None
    assert "无法确定" in run["result"]["display"]


async def test_param_without_draft_forms_candidate(pricing_model_env):
    """F02：受控参数明确、无草稿冲突——形成经领域规则处理的 15% 候选。"""
    env = pricing_model_env
    await select_scene(env["model"], "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="已按 15% 形成候选。")
    session = await new_session(env["client"])
    before = (await env["client"].get("/api/business/quotes/Q101")).json()
    run = await wait_run(env["client"], await send_assist(
        env["client"], session, "r1-f02-param-ok", "请把折扣调整到 15%",
        page=quote_snapshot(discount=None)), {"waiting_action"})
    action = run["action"]
    assert action["payload"]["discount"] == 15
    # 确认前零写入；确认后领域规则保存并回读
    assert (await env["client"].get("/api/business/quotes/Q101")).json() == before
    decision = await env["client"].post(f"/api/actions/{action['id']}/decision",
                                        json={"decision": "confirm"})
    assert decision.status_code == 200
    saved = (await env["client"].get("/api/business/quotes/Q101")).json()
    assert saved["discount"] == 15 and saved["version"] != before["version"]


async def test_note_intent_conflicts_clarify(review_model_env):
    """F02：资料备注的对话内容与页面草稿冲突——明确说明；受控参数一致时成候选。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 对话引用「复核完成」，草稿是另一文本 → 澄清，无候选
    await select_scene(model, "review_lab.nl_propose_note",
                       reply="我会把备注改为「复核完成」。")
    run = await wait_run(client, await send_assist(
        client, session, "r1-f02-note-conflict", "请把备注改为「复核完成」",
        page=doc_snapshot(note="另一段草稿")), {"succeeded"})
    assert run["action"] is None
    display = run["result"]["display"]
    assert "复核完成" in display and "另一段草稿" in display
    # 受控参数与草稿一致 → 形成候选
    await select_scene(model, "review_lab.nl_propose_note",
                       params={"note": "复核完成"}, reply="已形成候选。")
    run2 = await wait_run(client, await send_assist(
        client, session, "r1-f02-note-ok", "把备注改为「复核完成」",
        page=doc_snapshot(note="复核完成")), {"waiting_action"})
    assert run2["action"]["payload"]["note"] == "[审阅建议] 复核完成"
    decision = await client.post(
        f"/api/actions/{run2['action']['id']}/decision", json={"decision": "reject"})
    assert decision.status_code == 200


async def test_preamble_not_shown_as_candidate(review_model_env):
    """F02：模型的文字说明不再并入候选消息（保留为运行证据）。"""
    env = review_model_env
    client = env["client"]
    await select_scene(env["model"], "review_lab.nl_propose_note",
                       reply="这是模型的自由说明文字，不应出现在候选消息里。")
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "r1-f02-preamble", "按草稿形成候选"), {"waiting_action"})
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    last = conversation["messages"][-1]["content"]
    assert "自由说明文字" not in last, "未经领域核验的模型前导混入候选消息"
    assist_step = next(s for s in run["steps"] if s.get("assist") == ASSIST)
    assert assist_step["decision"]["preamble_preview"].startswith("这是模型的自由说明")
