"""CF-WO-006 R4 整改验证（本机合成，模型协议替身捕获实际输入）。

R4-01（F11）：历史选择、显式引用、执行期复核与读取遮蔽使用**同一**现行授权
判定——派生撤权判断覆盖运行实际记录的引用与已选历史来源；来源已被过滤或
预算未选到不得视为有权。
- 普通跨页：002 的历史形成含其标记的助手回答；撤权后该回答在会话已遮蔽，
  在 001 继续工作时，路由与显式 Agent 的实际模型输入、运行快照与可读步骤
  均不含该标记；有权历史与当前请求保留，权限恢复后正常使用。
- 显式引用：指向已遮蔽回答的引用被服务端明确拒绝（422，可理解提示），替身
  零请求；恢复权限后同一引用可用；跨会话/跨用户拒绝不变。
"""

from __future__ import annotations

import json

import psycopg
import pytest

from conftest import (captured_model_requests, client_for, doc_snapshot,
                      login, new_session, sync_dsn, wait_run)


ROUTE = "foundation.route"


async def send_route(client, session: str, request_id: str, prompt: str,
                     page: dict | None = None, references: list[str] | None = None,
                     delay_ms: int = 5):
    body = {"request_id": request_id, "scene_id": ROUTE, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms}
    if references:
        body["references"] = {"message_ids": references}
    return await client.post(f"/api/sessions/{session}/turns", json=body)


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


async def script(model, items: list[dict]):
    response = await model["client"].post("/test/script", json=items)
    assert response.status_code == 200, response.text


async def test_crosspage_derived_answer_not_resent_after_revocation(review_model_env):
    """F11 主反例：普通跨页历史形成的已遮蔽回答，不再经新请求送给模型。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 资料 002 产生一条历史（跨页来源标记）
    await explicit_turn(client, session, "r4-seed", "跨页派生子标记",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    # 在资料 001 不限定引用地继续：模型回答携带 002 的标记（有权时的派生回答）
    await script(model, [
        {"content": json.dumps({"kind": "clarify",
                                "question": "确认背景：跨页派生子标记？"},
                               ensure_ascii=False)}])
    derived_id = (await send_route(client, session, "r4-derived", "继续处理资料 001")).json()["id"]
    derived = await wait_run(client, derived_id, {"succeeded"})
    assert "跨页派生子标记" in derived["result"]["display"]
    # 有权时模型确实收到了 002 的历史（对照）
    captured = await captured_model_requests(model)
    assert "跨页派生子标记" in json.dumps(captured[0]["payload"]["messages"],
                                          ensure_ascii=False)
    # 撤权：读取遮蔽；再发起 001 的工作请求——输入/快照/步骤不含该标记
    await set_visibility(env["db"], "002", "restricted")
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    assert not any("跨页派生子标记" in m["content"] for m in conversation["messages"])
    await script(model, [
        {"content": json.dumps({"kind": "clarify", "question": "继续？"},
                               ensure_ascii=False)}])
    next_id = (await send_route(client, session, "r4-next", "在 001 上继续")).json()["id"]
    next_run = await wait_run(client, next_id, {"succeeded"})
    captured = await captured_model_requests(model)
    route_text = json.dumps(captured[-1]["payload"]["messages"], ensure_ascii=False)
    assert "跨页派生子标记" not in route_text, "已遮蔽的派生回答仍被发送给模型"
    assert "在 001 上继续" in route_text  # 当前任务不受影响
    assert "跨页派生子标记" not in json.dumps(next_run["snapshot"], ensure_ascii=False)
    assert "跨页派生子标记" not in json.dumps(next_run["steps"], ensure_ascii=False)
    # 显式 Agent 入口同样判定
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}]},
        {"content": "显式回答"}])
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r4-next-explicit", "scene_id": "review_lab.nl_explain",
        "prompt": "显式继续", "page": doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    await wait_run(client, response.json()["id"], {"succeeded"})
    captured = await captured_model_requests(model)
    agent_text = json.dumps(captured[-2]["payload"]["messages"], ensure_ascii=False)
    assert "跨页派生子标记" not in agent_text
    # 恢复权限后：同会话历史（含该派生回答）可正常使用
    await set_visibility(env["db"], "002", "normal")
    await script(model, [
        {"content": json.dumps({"kind": "clarify", "question": "恢复后？"},
                               ensure_ascii=False)}])
    run_id = (await send_route(client, session, "r4-restored", "恢复后继续")).json()["id"]
    await wait_run(client, run_id, {"succeeded"})
    captured = await captured_model_requests(model)
    assert "跨页派生子标记" in json.dumps(captured[-1]["payload"]["messages"],
                                          ensure_ascii=False)


async def test_reference_to_masked_answer_rejected_and_restored(review_model_env):
    """F11 引用反例：指向已遮蔽回答的引用明确拒绝（422 + 可理解提示），
    替身零请求；恢复权限后同一引用可用；无权/他会话引用照旧拒绝。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await explicit_turn(client, session, "r4-ref-seed", "引用派生丑标记",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    seed = next(m for m in conversation["messages"] if "引用派生丑标记" in m["content"])
    await script(model, [
        {"content": json.dumps({"kind": "clarify",
                                "question": "确认引用：引用派生丑标记？"},
                               ensure_ascii=False)}])
    derived_id = (await send_route(client, session, "r4-ref-derived", "按引用回答",
                                   references=[seed["id"]])).json()["id"]
    await wait_run(client, derived_id, {"succeeded"})
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    masked_answer = next(m for m in conversation["messages"]
                         if m["role"] == "assistant" and m["run_id"] == derived_id)
    # 撤权：页面可将该回答标记为已遮蔽；点击"引用"并发送 → 服务端明确拒绝
    await set_visibility(env["db"], "002", "restricted")
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    masked = next(m for m in conversation["messages"] if m["id"] == masked_answer["id"])
    assert "按源对象现行授权遮蔽" in masked["content"]
    response = await send_route(client, session, "r4-ref-blocked", "引用那条回答",
                                references=[masked_answer["id"]])
    assert response.status_code == 422, response.text
    assert "已遮蔽" in response.json()["detail"] or "撤权" in response.json()["detail"]
    # 被拒绝的引用不产生新的模型请求（此前合法请求仍为 1 次）
    assert len(await captured_model_requests(model)) == 1
    # 恢复权限后：同一引用可用
    await set_visibility(env["db"], "002", "normal")
    await script(model, [
        {"content": json.dumps({"kind": "clarify", "question": "恢复后补问？"},
                               ensure_ascii=False)}])
    response = await send_route(client, session, "r4-ref-restored", "恢复后引用那条",
                                references=[masked_answer["id"]])
    assert response.status_code == 202, response.text
    await wait_run(client, response.json()["id"], {"succeeded"})
    captured = await captured_model_requests(model)
    assert "引用派生丑标记" in json.dumps(captured[-1]["payload"]["messages"],
                                          ensure_ascii=False)


async def test_unified_judgment_covers_filtered_and_unselected_sources(review_model_env):
    """R4-01 边缘：被撤权来源已从候选消息中过滤（by_id 查不到）时不得视为有权——
    形成该回答时引用的来源消息已不在当前候选中，派生回答同样被剔除。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await explicit_turn(client, session, "r4-filter-seed", "被过滤来源标记寅",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    seed = next(m for m in conversation["messages"] if "被过滤来源标记寅" in m["content"])
    await script(model, [
        {"content": json.dumps({"kind": "clarify",
                                "question": "确认：被过滤来源标记寅？"},
                               ensure_ascii=False)}])
    derived_id = (await send_route(client, session, "r4-filter-derived", "引用处理",
                                   references=[seed["id"]])).json()["id"]
    await wait_run(client, derived_id, {"succeeded"})
    await set_visibility(env["db"], "002", "restricted")
    # 新请求：002 的来源消息本身已被来源规则过滤（by_id 查不到）——派生回答
    # 仍须按统一判定剔除，不得漏检
    await script(model, [
        {"content": json.dumps({"kind": "clarify", "question": "继续？"},
                               ensure_ascii=False)}])
    run_id = (await send_route(client, session, "r4-filter-next", "继续")).json()["id"]
    await wait_run(client, run_id, {"succeeded"})
    captured = await captured_model_requests(model)
    text = json.dumps(captured[-1]["payload"]["messages"], ensure_ascii=False)
    assert "被过滤来源标记寅" not in text
    # 用户自己的消息不受影响：本次请求仍在模型输入中
    assert "继续" in text
    await set_visibility(env["db"], "002", "normal")
