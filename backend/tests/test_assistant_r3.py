"""CF-WO-011 R3：派生候选撤权（F06）与候选意图歧义（F07）定向检查。

- F06：候选（动作）及其各读取入口（会话、运行详情、页面活动、动作详情）
  遵守候选**实际来源**（冻结引用、已选历史、工具实际读取对象）的现行领域
  授权——来源撤权或无法确认时遮蔽候选内容、确认被服务端拦截（零写入、无
  远端副作用、候选保持待确认并明确说明）；恢复授权后可读、可确认；拒绝
  （不采用）在撤权期间仍可用且不泄露；已授权对照与跨页归属不回退。
- F07：用户明确提出多个互斥目标（"从 10% 调到 15% 还是 20%"、
  "改成「甲」还是「乙」"）未选择时，即使某选项与页面草稿或模型参数一致，
  也澄清、无候选、零写入；"从 10% 调到 15%"等明确目标不误判；用户随后
  明确选择后按领域规则生成候选并经人工确认。
"""

from __future__ import annotations

import json

import psycopg

from conftest import doc_snapshot, new_session, sync_dsn, wait_run

ASSIST = "foundation.assist"
MARKER = "SYNTHETIC_DERIVED_NOTE_002"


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


# ------------------------------------------- F06 派生候选撤权

async def _derived_note_candidate(env, marker: str = MARKER):
    """形成"读取 002 派生、写入 001"的待确认候选（合成探针形态）。"""
    client, model = env["client"], env["model"]
    set_visibility_sync(env["db"], "002", "normal", note=marker)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        # CF-WO-012 W01：选择被记录后图立即结束——说明文字与选择同一条消息
        {"tool_calls": [{"name": "select_scene", "arguments": {
            "scene_id": "review_lab.nl_propose_note", "params": {"note": marker}}}],
         "content": "已形成候选。"}])
    session = await new_session(client)
    page = {"page_id": "review_lab.document",
            "object": {"type": "review_lab.document", "id": "001", "version": "1"},
            "draft": {}, "draft_base_version": "1"}
    run_id = await send_assist(client, session, "r3-f06-derived",
                               "参考资料 002 拟定备注候选", page)
    run = await wait_run(client, run_id, {"waiting_action"})
    assert marker in json.dumps(run["action"], ensure_ascii=False)
    # 原对象归属：候选目标固定为受理时的 001，不漂移到来源 002
    assert run["action"]["target"] == {"type": "review_lab.document",
                                       "id": "001", "version": "1"}
    return session, run


async def test_derived_action_masked_and_confirm_blocked(review_model_env):
    """F06（合成探针复现+恢复）：撤权后候选各入口遮蔽、确认拦截零写入；
    恢复授权后可读可确认。"""
    env = review_model_env
    client = env["client"]
    session, run = await _derived_note_candidate(env)
    action_id = run["action"]["id"]
    before = (await client.get("/api/business/documents/001")).json()
    # 撤权：会话、运行详情、动作详情、页面活动均不泄露来源内容
    set_visibility_sync(env["db"], "002", "restricted")
    conversation = await client.get(f"/api/sessions/{session}")
    detail = await client.get(f"/api/runs/{run['id']}")
    action = await client.get(f"/api/actions/{action_id}")
    activity = await client.get(
        "/api/pages/review_lab.document/runs",
        params={"object_type": "review_lab.document", "object_id": "001"})
    for name, response in (("会话", conversation), ("运行详情", detail),
                           ("动作详情", action), ("页面活动", activity)):
        assert response.status_code == 200, (name, response.text)
        assert MARKER not in response.text, f"{name}仍泄露撤权来源内容"
    assert action.json().get("masked") is True
    assert action.json()["status"] == "pending"  # 状态与定位保留
    # 直接提交确认：服务端拦截，零写入、明确冲突状态
    decision = await client.post(f"/api/actions/{action_id}/decision",
                                 json={"decision": "confirm"})
    assert decision.status_code == 409, decision.text
    assert "实际来源" in decision.json()["detail"]
    assert (await client.get("/api/business/documents/001")).json() == before, \
        "撤权来源的派生候选被确认写入"
    assert (await client.get(f"/api/actions/{action_id}")).json()["status"] == "pending"
    # 恢复授权：内容随读取还原，确认按既有规则写入并回读
    set_visibility_sync(env["db"], "002", "normal")
    restored = await client.get(f"/api/actions/{action_id}")
    assert MARKER in restored.text and restored.json().get("masked") is not True
    decision2 = await client.post(f"/api/actions/{action_id}/decision",
                                  json={"decision": "confirm"})
    assert decision2.status_code == 200, decision2.text
    saved = (await client.get("/api/business/documents/001")).json()
    assert MARKER in saved["note"] and saved["version"] != before["version"]


async def test_authorized_derived_action_confirm_writes(review_model_env):
    """F06 对照：来源始终有权时，派生候选确认正常写入（不回退）。"""
    env = review_model_env
    client = env["client"]
    _, run = await _derived_note_candidate(env)
    action = (await client.get(f"/api/actions/{run['action']['id']}")).json()
    assert MARKER in json.dumps(action, ensure_ascii=False)
    decision = await client.post(f"/api/actions/{run['action']['id']}/decision",
                                 json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    assert MARKER in (await client.get("/api/business/documents/001")).json()["note"]


async def test_referenced_source_revocation_blocks_confirm(review_model_env):
    """F06：候选绑定**显式引用**来源——引用对象撤权后动作遮蔽、确认拦截。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    set_visibility_sync(env["db"], "002", "normal")
    # 运行 A：在 002 页面形成一条助手回答（引用目标）
    await script(model, [{"content": "资料 002 的合成结论"}])
    session = await new_session(client)
    run_a = await wait_run(client, await send_assist(
        client, session, "r3-f06-ref-a", "总结这份资料",
        doc_snapshot("002")), {"succeeded"})
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assistant = next(m for m in visible["messages"]
                     if m["role"] == "assistant" and m.get("run_id") == run_a["id"])
    # 运行 B：在 001 页面引用该回答形成备注候选
    await select_scene(model, "review_lab.nl_propose_note",
                       params={"note": "参考结论"}, reply="已形成候选。")
    run_b = await wait_run(client, await send_assist(
        client, session, "r3-f06-ref-b", "按引用内容形成备注候选",
        doc_snapshot(note="参考结论"), references=[assistant["id"]]),
        {"waiting_action"})
    action_id = run_b["action"]["id"]
    before = (await client.get("/api/business/documents/001")).json()
    # 引用来源撤权 → 动作遮蔽、确认拦截、零写入
    set_visibility_sync(env["db"], "002", "restricted")
    action = await client.get(f"/api/actions/{action_id}")
    assert action.status_code == 200 and action.json().get("masked") is True
    decision = await client.post(f"/api/actions/{action_id}/decision",
                                 json={"decision": "confirm"})
    assert decision.status_code == 409, decision.text
    assert (await client.get("/api/business/documents/001")).json() == before


async def test_reject_remains_available_when_source_revoked(review_model_env):
    """F06：撤权期间不采用（reject）仍可用——安全收回候选且零写入、不泄露。"""
    env = review_model_env
    client = env["client"]
    _, run = await _derived_note_candidate(env)
    action_id = run["action"]["id"]
    before = (await client.get("/api/business/documents/001")).json()
    set_visibility_sync(env["db"], "002", "restricted")
    decision = await client.post(f"/api/actions/{action_id}/decision",
                                 json={"decision": "reject"})
    assert decision.status_code == 200, decision.text
    assert decision.json()["status"] == "rejected"
    action = await client.get(f"/api/actions/{action_id}")
    assert action.json()["status"] == "rejected" and MARKER not in action.text
    assert (await client.get("/api/business/documents/001")).json() == before


# ------------------------------------------- F07 候选意图歧义

async def test_alternative_targets_clarify(pricing_model_env):
    """F07（合成探针复现）："从 10% 调到 15% 还是 20%"——即使草稿与模型
    参数都是 15%，仍澄清、无候选、零写入；用户明确选择后形成所选候选。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    before = (await client.get("/api/business/quotes/Q101")).json()
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="按 15% 形成候选。")
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "r3-f07-alternative",
        "从 10% 调到 15% 还是 20%？请先帮我形成候选",
        page=quote_snapshot(15)), {"waiting_action", "succeeded", "failed"})
    candidate = run["action"]["payload"]["discount"] if run.get("action") else None
    assert candidate is None and run["status"] == "succeeded", \
        "两个互斥目标存在歧义却形成候选"
    display = run["result"]["display"]
    assert "15%" in display and "20%" in display and "未形成候选" in display
    assert (await client.get("/api/business/quotes/Q101")).json() == before
    # 用户明确选择后：以用户选择为准形成候选，确认后保存回读
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="按 15% 形成候选。")
    run2 = await wait_run(client, await send_assist(
        client, session, "r3-f07-chosen", "选 15%",
        page=quote_snapshot(15)), {"waiting_action"})
    assert run2["action"]["payload"]["discount"] == 15
    decision = await client.post(
        f"/api/actions/{run2['action']['id']}/decision", json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    assert (await client.get("/api/business/quotes/Q101")).json()["discount"] == 15


async def test_clear_from_to_still_not_ambiguous(pricing_model_env):
    """F07 对照："从 10% 调到 15%"有明确目标——不被新增备选识别误判。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    await select_scene(model, "pricing_lab.nl_propose_discount",
                       params={"discount": 15}, reply="按 15% 形成候选。")
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "r3-f07-clear", "从 10% 调到 15%，形成候选",
        page=quote_snapshot(15)), {"waiting_action"})
    assert run["action"]["payload"]["discount"] == 15
    decision = await client.post(
        f"/api/actions/{run['action']['id']}/decision", json={"decision": "reject"})
    assert decision.status_code == 200


async def test_note_alternative_targets_clarify(review_model_env):
    """F07：资料备注同类——"改成「甲」还是「乙」"即使与草稿/参数一致也澄清；
    用户明确选择后形成候选并确认。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    before = (await client.get("/api/business/documents/001")).json()
    session = await new_session(client)
    await select_scene(model, "review_lab.nl_propose_note",
                       params={"note": "复核完成"}, reply="按「复核完成」形成候选。")
    run = await wait_run(client, await send_assist(
        client, session, "r3-f07-note-alt",
        "把备注改成「按时交付」还是「复核完成」？",
        page=doc_snapshot(note="复核完成")), {"succeeded"})
    assert run["action"] is None and "未形成候选" in run["result"]["display"]
    assert (await client.get("/api/business/documents/001")).json() == before
    await select_scene(model, "review_lab.nl_propose_note",
                       params={"note": "复核完成"}, reply="按「复核完成」形成候选。")
    run2 = await wait_run(client, await send_assist(
        client, session, "r3-f07-note-chosen", "选「复核完成」",
        page=doc_snapshot(note="复核完成")), {"waiting_action"})
    assert run2["action"]["payload"]["note"] == "[审阅建议] 复核完成"
    decision = await client.post(
        f"/api/actions/{run2['action']['id']}/decision", json={"decision": "confirm"})
    assert decision.status_code == 200, decision.text
    saved = (await client.get("/api/business/documents/001")).json()
    assert saved["note"] == "[审阅建议] 复核完成"
