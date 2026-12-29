"""CF-WO-011 R2：工具来源派生撤权（F04）与意图一致性收口（F05）定向检查。

- F04：助手工具读取**获准的**其他对象后，该对象授权被撤销时，其派生内容
  （助手回答、运行结果、工具输出）不得继续出现在会话消息、运行视图或后续
  模型请求中；工具结果与下一次模型发送之间发生的撤权同样阻断发送；跨页面
  继续同一会话、显式引用被遮蔽回答均不绕过；未撤权时历史保持可用（不过度
  遮蔽）。
- F05：用户明确目标优先于模型参数与页面草稿（冲突必澄清，绝不静默采用）；
  多值歧义（"15% 或 30%"）澄清且零写入；明确目标（"从 10% 调到 15%"）不
  误判为歧义；资料备注路径同一规则。澄清后用户再次明确目标时以用户选择为
  准（仍经领域规则校验与人工确认）。
"""

from __future__ import annotations

import json

import psycopg
import pytest
from sqlalchemy import update

from conftest import (captured_model_requests, doc_snapshot, new_session,
                      sync_dsn, wait_run)

ASSIST = "foundation.assist"


async def send_assist(client, session: str, request_id: str, prompt: str,
                      page: dict | None = None, delay_ms: int = 1,
                      references: list[str] | None = None,
                      expect: int = 202):
    body = {"request_id": request_id, "scene_id": ASSIST, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms}
    if references:
        body["references"] = {"message_ids": references}
    response = await client.post(f"/api/sessions/{session}/turns", json=body)
    assert response.status_code == expect, response.text
    return response.json().get("id") if expect == 202 else response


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


def set_visibility_sync(db_name: str, document_id: str, visibility: str,
                        note: str | None = None) -> None:
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as db:
        if note is None:
            db.execute("UPDATE review_lab_documents SET visibility=%s WHERE id=%s",
                       (visibility, document_id))
        else:
            db.execute("UPDATE review_lab_documents SET visibility=%s, note=%s"
                       " WHERE id=%s", (visibility, note, document_id))


# ------------------------------------------- F04 工具来源派生撤权

async def test_cross_object_derived_masked_after_revocation(review_model_env):
    """F04（合成探针复现）：获准读取 002 → 撤权后派生内容全面遮蔽。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    marker = "SYNTHETIC_OTHER_OBJECT_REVOKED"
    set_visibility_sync(env["db"], "002", "normal", note=marker)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"content": "资料 002 的合成结果为 " + marker}])
    session = await new_session(client)
    first = await send_assist(client, session, "r2-f04-cross-1", "请检查资料 002")
    first_run = await wait_run(client, first, {"succeeded", "failed"})
    assert first_run["status"] == "succeeded", first_run
    # 获准期间：工具结果如实进入模型请求
    assert marker in json.dumps(await captured_model_requests(model),
                                ensure_ascii=False)
    # 撤权：会话消息、运行视图、运行详情均不得再出现该内容
    set_visibility_sync(env["db"], "002", "restricted")
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assert marker not in json.dumps(visible.get("messages", []), ensure_ascii=False), \
        "撤权后派生助手回答仍可见"
    assert marker not in json.dumps(visible.get("runs", []), ensure_ascii=False), \
        "撤权后运行视图仍含来源内容"
    detail = (await client.get(f"/api/runs/{first}")).json()
    assert marker not in json.dumps(detail, ensure_ascii=False), \
        "撤权后运行详情仍含来源内容"
    masked_run = next(run for run in visible["runs"] if run["id"] == first)
    assert masked_run.get("derived_masked") is True
    # 后续模型请求不得再携带该内容（历史选择同一判定）
    await model["client"].post("/test/reset")
    await script(model, [{"content": "合成跟进回答"}])
    second = await send_assist(client, session, "r2-f04-cross-2", "继续刚才的工作")
    second_run = await wait_run(client, second, {"succeeded", "failed"})
    assert second_run["status"] == "succeeded", second_run
    assert marker not in json.dumps(await captured_model_requests(model),
                                    ensure_ascii=False), \
        "撤权后来源内容仍被送入后续模型请求"


async def test_mid_turn_revocation_blocks_followup_model_send(review_model_env):
    """F04：工具结果与下一次模型发送之间发生撤权——停止后续模型请求。"""
    env = review_model_env
    app, client, model = env["app"], env["client"], env["model"]
    marker = "SYNTHETIC_MID_TURN_REVOKED"
    set_visibility_sync(env["db"], "002", "normal", note=marker)
    from domains.review_lab.backend import Document
    domain = app.state.domain
    original = domain.read_document

    async def flipping_read(db, actor, payload):
        """模拟时序：读取获准并完成，紧接着（下一次模型发送前）授权被撤销。"""
        result = await original(db, actor, payload)
        if str(payload.get("id")) == "002":
            async with app.state.sessions() as db2, db2.begin():
                await db2.execute(
                    update(Document).where(Document.id == "002")
                    .values(visibility="restricted"))
        return result

    domain.read_document = flipping_read
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"content": "不应到达的二次回应 " + marker}])
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "r2-f04-midturn", "请读取资料 002 并总结"), {"failed"})
    assert "已被领域规则限制" in run["error"] and "模型等待期间" in run["error"]
    # 工具结果从未进入任何实际发出的模型请求
    assert marker not in json.dumps(await captured_model_requests(model),
                                    ensure_ascii=False), \
        "撤权后的工具结果仍被发给模型"
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    assert marker not in json.dumps(conversation, ensure_ascii=False)


async def test_cross_page_followup_excludes_tainted_history(review_model_env):
    """F04：跨页面继续同一会话——被撤权来源的派生回答同样不进入模型输入；
    未撤权的其他历史保持可用（不过度排除跨页历史）。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    marker = "SYNTHETIC_CROSS_PAGE_SOURCE"
    set_visibility_sync(env["db"], "002", "normal", note=marker)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"content": "跨页来源结果 " + marker}])
    session = await new_session(client)
    first = await wait_run(client, await send_assist(
        client, session, "r2-f04-xpage-1", "请检查资料 002"), {"succeeded"})
    assert first["status"] == "succeeded"
    set_visibility_sync(env["db"], "002", "restricted")
    # 从无对象的概览页继续同一会话（每次请求绑定当时页面；历史选择规则一致）
    list_page = {"page_id": "review_lab.overview", "object": None, "draft": {}}
    await model["client"].post("/test/reset")
    await script(model, [{"content": "概览页跟进回答"}])
    second = await wait_run(client, await send_assist(
        client, session, "r2-f04-xpage-2", "继续刚才的工作",
        page=list_page), {"succeeded", "failed"})
    assert second["status"] == "succeeded", second
    assert marker not in json.dumps(await captured_model_requests(model),
                                    ensure_ascii=False), \
        "跨页面继续时被撤权来源的派生内容仍进入模型请求"


async def test_reference_to_derived_tainted_message_rejected(review_model_env):
    """F04：显式引用被遮蔽的派生回答——服务端明确拒绝（422），不绕过遮蔽。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    marker = "SYNTHETIC_REFERENCE_BLOCKED"
    set_visibility_sync(env["db"], "002", "normal", note=marker)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"content": "引用探针结果 " + marker}])
    session = await new_session(client)
    first = await wait_run(client, await send_assist(
        client, session, "r2-f04-ref-1", "请检查资料 002"), {"succeeded"})
    set_visibility_sync(env["db"], "002", "restricted")
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assistant = next(m for m in visible["messages"]
                     if m["role"] == "assistant" and m.get("run_id") == first["id"])
    await send_assist(client, session, "r2-f04-ref-2", "根据引用的内容继续",
                      references=[assistant["id"]], expect=422)


async def test_authorized_history_remains_available(review_model_env):
    """F04 对照：来源未撤权时，工具派生的历史回答照常进入后续模型请求
    （不因为引入来源跟踪而过度排除历史）。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    marker = "SYNTHETIC_STILL_AUTHORIZED"
    set_visibility_sync(env["db"], "002", "normal", note=marker)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"content": "有权来源结果 " + marker}])
    session = await new_session(client)
    first = await wait_run(client, await send_assist(
        client, session, "r2-f04-keep-1", "请检查资料 002"), {"succeeded"})
    assert first["status"] == "succeeded"
    await model["client"].post("/test/reset")
    await script(model, [{"content": "跟进回答"}])
    second = await wait_run(client, await send_assist(
        client, session, "r2-f04-keep-2", "继续刚才的工作"), {"succeeded"})
    assert second["status"] == "succeeded"
    assert marker in json.dumps(await captured_model_requests(model),
                                ensure_ascii=False), \
        "来源仍有权时历史被错误排除"
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assert marker in json.dumps(visible["messages"], ensure_ascii=False)


# ------------------------------------------- F05 意图一致性收口

async def test_user_target_beats_conflicting_param_then_confirm(pricing_model_env):
    """F05（合成探针复现）：用户明确 15%，模型参数 20%、草稿 20% —— 澄清，
    绝不静默采用 20%；澄清后用户再次确认 15% → 以用户选择为准形成候选。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    before = (await client.get("/api/business/quotes/Q101")).json()
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 20}, reply="建议折扣 20%。")
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "r2-f05-conflict", "请把折扣调整到 15%，并生成候选",
        page=quote_snapshot(20)), {"waiting_action", "succeeded", "failed"})
    candidate = run["action"]["payload"]["discount"] if run.get("action") else None
    assert candidate in (None, 15), "模型参数与草稿一致时覆盖了用户明确的 15%"
    assert run["status"] == "succeeded" and run["action"] is None
    display = run["result"]["display"]
    assert "15%" in display and "20%" in display and "未形成候选" in display
    assert (await client.get("/api/business/quotes/Q101")).json() == before, \
        "冲突澄清不得写入正式数据"
    # 澄清后用户在同会话再次明确同一目标 → 以用户选择为准（草稿不静默使用）
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="好的，按 15% 形成候选。")
    run2 = await wait_run(client, await send_assist(
        client, session, "r2-f05-confirmed", "选 15%",
        page=quote_snapshot(20)), {"waiting_action"})
    assert run2["action"]["payload"]["discount"] == 15
    decision = await client.post(
        f"/api/actions/{run2['action']['id']}/decision", json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    saved = (await client.get("/api/business/quotes/Q101")).json()
    assert saved["discount"] == 15 and saved["version"] != before["version"]


async def test_multi_value_ambiguity_then_clear_choice(pricing_model_env):
    """F05（合成探针复现）："15% 或 30%" 无明确目标 → 澄清、无候选、零写入；
    用户随后明确选择 → 形成所选值候选。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    before = (await client.get("/api/business/quotes/Q101")).json()
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={}, reply="我将根据你的请求形成候选。")
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "r2-f05-ambiguous", "15% 或 30%，帮我形成候选",
        page=quote_snapshot(20)), {"waiting_action", "succeeded", "failed"})
    candidate = run["action"]["payload"]["discount"] if run.get("action") else None
    assert candidate is None and run["status"] == "succeeded", \
        "多值歧义未澄清即生成候选"
    display = run["result"]["display"]
    assert "15%" in display and "30%" in display and "未形成候选" in display
    assert (await client.get("/api/business/quotes/Q101")).json() == before
    # 用户明确选择后形成 15% 候选；不采用（reject）零写入
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="按 15% 形成候选。")
    run2 = await wait_run(client, await send_assist(
        client, session, "r2-f05-chosen", "选 15%",
        page=quote_snapshot(20)), {"waiting_action"})
    assert run2["action"]["payload"]["discount"] == 15
    decision = await client.post(
        f"/api/actions/{run2['action']['id']}/decision", json={"decision": "reject"})
    assert decision.status_code == 200, decision.text
    assert (await client.get("/api/business/quotes/Q101")).json() == before


async def test_from_to_clear_target_not_ambiguous(pricing_model_env):
    """F05："从 10% 调到 15%" 有明确目标——不是多值歧义；参数/草稿一致时
    直接形成 15% 候选；草稿冲突时仍澄清（不误判也不静默）。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="按 15% 形成候选。")
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "r2-f05-fromto", "从 10% 调到 15%，形成候选",
        page=quote_snapshot(15)), {"waiting_action"})
    assert run["action"]["payload"]["discount"] == 15, \
        "明确目标被误判为歧义"
    # 同一句式但草稿是 20%：目标与草稿冲突 → 澄清而非静默采用草稿
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="按 15% 形成候选。")
    session2 = await new_session(client)
    run2 = await wait_run(client, await send_assist(
        client, session2, "r2-f05-fromto-draft", "从 10% 调到 15%，形成候选",
        page=quote_snapshot(20)), {"succeeded"})
    assert run2["action"] is None and "无法确定" in run2["result"]["display"]


async def test_rule_adjusted_candidate_and_missing_target(pricing_model_env):
    """F05：一致意图下领域护栏实际调整候选（30% → 毛利护栏回退）；未给明确
    目标且无草稿/参数时澄清（无候选、零写入）。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    before = (await client.get("/api/business/quotes/Q101")).json()
    # 用户目标 25%、参数与草稿一致 → 候选经毛利护栏回退（Q101：12000/9000，
    # 25% 毛利为 0 < 200 → 回退一档 20%），显示如实标注依据与实际调整
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 25}, reply="按 25% 试算。")
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "r2-f05-guard", "请把折扣调到 25%",
        page=quote_snapshot(25)), {"waiting_action"})
    action = run["action"]
    assert action["payload"]["discount"] == 20, "领域护栏未实际调整候选"
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    last = conversation["messages"][-1]["content"]
    assert "25%" in last and "20%" in last, "候选说明未如实标注依据与实际调整"
    decision = await client.post(f"/api/actions/{action['id']}/decision",
                                 json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    assert (await client.get("/api/business/quotes/Q101")).json()["discount"] == 20
    # 恢复现场后：无目标、无参数、无草稿 → 澄清（信息不足），零写入
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE pricing_lab_quotes SET discount=%s, revision=%s"
                   " WHERE id='Q101'", (before["discount"], int(before["version"])))
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={}, reply="我来处理。")
    session2 = await new_session(client)
    run2 = await wait_run(client, await send_assist(
        client, session2, "r2-f05-no-target", "帮我调一下折扣",
        page=quote_snapshot(None)), {"succeeded"})
    assert run2["action"] is None and "未形成候选" in run2["result"]["display"]
    assert (await client.get("/api/business/quotes/Q101")).json() == before


async def test_note_target_conflict_and_ambiguity(review_model_env):
    """F05：资料备注路径同一规则——用户明确目标与模型参数冲突 → 澄清；
    多段引用无明确目标 → 澄清；澄清后用户再次明确 → 以用户选择为准。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    before = (await client.get("/api/business/documents/001")).json()
    session = await new_session(client)
    # 1) 用户目标「复核完成」与模型参数「另一段」冲突 → 澄清
    await select_scene(model, "review_lab.nl_propose_note",
                       params={"note": "另一段理解"}, reply="我认为应是另一段。")
    run = await wait_run(client, await send_assist(
        client, session, "r2-f05-note-conflict", "请把备注改成「复核完成」",
        page=doc_snapshot(note="需要复核")), {"succeeded"})
    assert run["action"] is None
    display = run["result"]["display"]
    assert "复核完成" in display and "另一段理解" in display \
        and "未形成候选" in display
    # 2) 多段引用无明确目标 → 歧义澄清
    await select_scene(model, "review_lab.nl_propose_note",
                       params={}, reply="我来处理备注。")
    run2 = await wait_run(client, await send_assist(
        client, session, "r2-f05-note-ambiguous",
        "备注写成「按时交付」或「复核完成」？",
        page=doc_snapshot(note="需要复核")), {"succeeded"})
    assert run2["action"] is None and "未形成候选" in run2["result"]["display"]
    assert (await client.get("/api/business/documents/001")).json() == before, \
        "澄清不得写入正式数据"
    # 3) 澄清后用户再次明确同一目标 → 以用户选择为准，确认后保存
    await select_scene(model, "review_lab.nl_propose_note",
                       params={"note": "复核完成"}, reply="按「复核完成」形成候选。")
    run3 = await wait_run(client, await send_assist(
        client, session, "r2-f05-note-confirmed", "把备注改成「复核完成」",
        page=doc_snapshot(note="需要复核")), {"waiting_action"})
    assert run3["action"]["payload"]["note"] == "[审阅建议] 复核完成"
    decision = await client.post(
        f"/api/actions/{run3['action']['id']}/decision", json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    saved = (await client.get("/api/business/documents/001")).json()
    assert saved["note"] == "[审阅建议] 复核完成"
