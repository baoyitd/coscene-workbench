"""CF-WO-006 R3 整改验证（本机合成，模型协议替身捕获实际输入）。

- R3-01/F09：读取中已遮蔽的派生助手消息，不再通过新一轮路由或 Agent 历史
  送回模型；有权历史与当前任务保留，受理截点不变。
- R3-01/F10：Agent 工具回合之间发生撤权时，下一轮模型请求发送前明确停止
  （不发送该轮），提示重新发起；无撤权的正常工具闭环保持成功。
"""

from __future__ import annotations

import asyncio
import json

import psycopg
import pytest

from conftest import (captured_model_requests, doc_snapshot, new_session,
                      sync_dsn, wait_run)


ROUTE = "foundation.route"


async def send_route(client, session: str, request_id: str, prompt: str,
                     page: dict | None = None, references: list[str] | None = None,
                     delay_ms: int = 5):
    body = {"request_id": request_id, "scene_id": ROUTE, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms}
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


async def script(model, items: list[dict]):
    response = await model["client"].post("/test/script", json=items)
    assert response.status_code == 200, response.text


async def test_masked_derived_message_not_resent_to_model(review_model_env):
    """F09：引用 002 → 模型补问包含引用原文（派生助手消息）；撤权后读取已遮蔽，
    继续同一会话时路由与显式 Agent 的实际模型输入均不含该标记；另一段有权
    历史与当前请求保留。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await explicit_turn(client, session, "r3-seed-ref", "派生标记壬",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    # 另一段有权历史（doc-001）
    await explicit_turn(client, session, "r3-seed-ok", "有权历史标记癸")
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    ref_message = next(m for m in conversation["messages"] if "派生标记壬" in m["content"])
    await script(model, [
        {"content": json.dumps({"kind": "clarify",
                                "question": "确认引用原文：派生标记壬？"},
                               ensure_ascii=False)}])
    run_id = await send_route(client, session, "r3-derived", "按引用回答",
                              references=[ref_message["id"]])
    run = await wait_run(client, run_id, {"succeeded"})
    assert "派生标记壬" in run["result"]["display"]
    # 撤权：会话读取已遮蔽（R2-04），但不得经新请求再次送入模型
    await set_visibility(env["db"], "002", "restricted")
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    assert not any("派生标记壬" in m["content"] for m in conversation["messages"])
    # 新一轮路由：实际模型输入不含派生标记；有权历史与当前请求保留
    await script(model, [
        {"content": json.dumps({"kind": "clarify", "question": "继续？"},
                               ensure_ascii=False)}])
    run_id = await send_route(client, session, "r3-next-route", "继续工作")
    await wait_run(client, run_id, {"succeeded"})
    captured = await captured_model_requests(model)
    route_text = json.dumps(captured[-1]["payload"]["messages"], ensure_ascii=False)
    assert "派生标记壬" not in route_text
    assert "有权历史标记癸" in route_text
    assert "继续工作" in route_text
    # 历史选择说明含派生剔除计数
    meta = (await client.get(f"/api/runs/{run_id}")).json()["snapshot"]["history_meta"]
    assert meta.get("denied_derived", 0) >= 1
    # 显式 Agent 入口同样：历史不含派生标记
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}]},
        {"content": "解释回答"}])
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r3-next-explicit", "scene_id": "review_lab.nl_explain",
        "prompt": "显式继续", "page": doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    await wait_run(client, response.json()["id"], {"succeeded"})
    captured = await captured_model_requests(model)
    agent_text = json.dumps(captured[-2]["payload"]["messages"], ensure_ascii=False)
    assert "派生标记壬" not in agent_text
    assert "有权历史标记癸" in agent_text
    await set_visibility(env["db"], "002", "normal")


async def test_midloop_revocation_stops_next_model_round(review_model_env):
    """F10：第一轮 Agent 模型请求发出后、替身延迟返回工具调用期间撤销历史
    来源；工具执行后，下一轮模型请求发送前明确停止（不发送该轮）。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await explicit_turn(client, session, "r3-mid-seed", "回合间撤权标记子",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    await script(model, [
        {"content": json.dumps({"kind": "select",
                                "scene_id": "review_lab.nl_explain", "params": {}},
                               ensure_ascii=False)},
        {"timeout_ms": 2500,
         "tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "001"}}]},
        {"content": "不应到达的回答"}])
    run_id = await send_route(client, session, "r3-midloop", "回合间撤权验证")
    await asyncio.sleep(0.4)
    await set_visibility(env["db"], "002", "restricted")
    run = await wait_run(client, run_id, {"failed"})
    await set_visibility(env["db"], "002", "normal")
    assert "已停止后续模型请求" in (run["error"] or "")
    # 请求计数：路由 1 + Agent 第一轮 1；工具执行后第二轮未发送
    captured = await captured_model_requests(model)
    assert len(captured) == 2
    # 工具仍真实执行了一次（第一轮允许）；最终回答未产生
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert len(tool_steps) == 1 and tool_steps[0]["status"] == "succeeded"
    assert "不应到达的回答" not in json.dumps(run, ensure_ascii=False)


async def test_normal_tool_loop_without_revocation_still_succeeds(review_model_env):
    """F10 对照：无撤权的正常工具闭环成功（两轮 Agent 请求均发送）。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await script(model, [
        {"content": json.dumps({"kind": "select",
                                "scene_id": "review_lab.nl_explain", "params": {}},
                               ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "001"}}]},
        {"content": "正常闭环回答"}])
    run_id = await send_route(client, session, "r3-normal", "正常闭环验证")
    run = await wait_run(client, run_id, {"succeeded"})
    assert "正常闭环回答" in run["result"]["display"]
    captured = await captured_model_requests(model)
    assert len(captured) == 3
