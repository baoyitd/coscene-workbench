"""CF-WO-006 R5 整改验证（本机合成，模型协议替身捕获实际输入）。

- R5-01（F12）：链式派生——002 历史被 001 的一次回答使用；正常长会话中最早
  来源被容量裁剪退出输入、派生回答仍被下次请求使用（先证实这两个前提，再撤
  权）；撤权后第二条派生回答在会话/运行/页面读取遮蔽，显式引用拒绝，新模型
  输入不含标记；恢复后按原语义读取/引用。
- R5-02（F13）：本人有权请求不被误拒——同一运行曾选择他对象历史，用户自己
  写的请求消息仍可被引用（202），模型收到；同一运行已遮蔽的助手回答仍被拒
  （422）、替身零新增请求。
"""

from __future__ import annotations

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


async def test_chained_derivation_masked_after_budget_trimming(review_model_env,
                                                               db_names):
    from conftest import create_instance_app, client_for, login, dsn, INSTANCES
    from foundation.contracts import ModelBinding
    env = review_model_env
    model = env["model"]
    # 小容量实例：使"最早来源被裁剪、派生回答仍被使用"的前提确定成立
    instance, root = INSTANCES[0]
    small = instance.model_copy(update={"models": {"default": ModelBinding(
        base_url=model["base"], model="cf-synthetic-nl",
        context_capacity=1900, output_reserve=100, timeout_ms=3000)}})
    app = create_instance_app(small, root, dsn(env["db"]),
                              synthetic_users={"alice": "Synthetic-Alice-123"})
    async with app.router.lifespan_context(app):
        client = await client_for(app)
        await login(client, "alice")
        session = await new_session(client)
        # 前提①：002 的历史被 001 的一次回答使用（替身脚本使回答含标记）
        await explicit_turn(client, session, "r5-seed", "链式原始标记卯",
                            page=doc_snapshot("002", "1", "第二份草稿"))
        await script(model, [
            {"content": json.dumps({"kind": "clarify",
                                    "question": "确认背景：链式原始标记卯？"},
                                   ensure_ascii=False)}])
        first_id = (await send_route(client, session, "r5-first", "先在 001 上处理")).json()["id"]
        first = await wait_run(client, first_id, {"succeeded"})
        assert "链式原始标记卯" in first["result"]["display"]
        # 一段填充历史：使最早 002 消息在下一请求的近似 token 预算中被裁剪，
        # 而最近的派生回答片段保留（片段计数：filler 390 + first 96 = 486 ≤
        # 预算 511 < 584 = +seed 98）
        await explicit_turn(client, session, "r5-filler", "填充" + "长" * 300)
        # 前提②：下一次请求仍使用第一条派生回答、最早 002 消息已被裁剪
        await script(model, [
            {"content": json.dumps({"kind": "clarify",
                                    "question": "接力回答：继续结合链式原始标记卯？"},
                                   ensure_ascii=False)}])
        second_id = (await send_route(client, session, "r5-second", "继续")).json()["id"]
        second = await wait_run(client, second_id, {"succeeded"})
        assert "链式原始标记卯" in second["result"]["display"]
        captured = await captured_model_requests(model)
        second_input = json.dumps(captured[-1]["payload"]["messages"], ensure_ascii=False)
        assert "确认背景：链式原始标记卯" in second_input, "派生回答未被使用（前提②不成立）"
        assert second_input.count("链式原始标记卯") == 1, \
            "最早来源未被裁剪或派生回答未保留（标记应只在派生回答中出现一次）"
        # 撤权：第二条派生回答（链式派生）在三读取路径遮蔽，且不再进模型
        await set_visibility(env["db"], "002", "restricted")
        conversation = (await client.get(f"/api/sessions/{session}")).json()
        assert not any("链式原始标记卯" in m["content"] for m in conversation["messages"])
        detail = (await client.get(f"/api/runs/{second_id}")).json()
        assert "链式原始标记卯" not in json.dumps(detail["result"], ensure_ascii=False)
        page_runs = (await client.get(
            "/api/pages/review_lab.document/runs"
            "?object_type=review_lab.document&object_id=001")).json()
        target = next(r for r in page_runs["runs"] if r["id"] == second_id)
        assert "链式原始标记卯" not in json.dumps(target["result"], ensure_ascii=False)
        # 显式引用第二条派生回答 → 拒绝；新路由请求模型输入不含标记
        masked_answer = next(m for m in conversation["messages"]
                             if m["role"] == "assistant" and m["run_id"] == second_id)
        response = await send_route(client, session, "r5-ref-blocked", "引用接力回答",
                                    references=[masked_answer["id"]])
        assert response.status_code == 422, response.text
        count_before = len(await captured_model_requests(model))
        await script(model, [
            {"content": json.dumps({"kind": "clarify", "question": "继续？"},
                                   ensure_ascii=False)}])
        run_id = (await send_route(client, session, "r5-next", "撤权后继续")).json()["id"]
        await wait_run(client, run_id, {"succeeded"})
        captured = await captured_model_requests(model)
        assert len(captured) == count_before + 1
        assert "链式原始标记卯" not in json.dumps(captured[-1]["payload"]["messages"],
                                                 ensure_ascii=False)
        # 恢复权限：读取与引用按原语义可用
        await set_visibility(env["db"], "002", "normal")
        detail = (await client.get(f"/api/runs/{second_id}")).json()
        assert "链式原始标记卯" in json.dumps(detail["result"], ensure_ascii=False)


async def test_own_user_message_reference_not_rejected(review_model_env):
    """F13：运行的历史曾含他对象，撤权后用户自己的请求消息仍可引用；
    同一运行已遮蔽的助手回答仍被拒。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await explicit_turn(client, session, "r5-own-seed", "本人请求背景源",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    await script(model, [
        {"content": json.dumps({"kind": "clarify",
                                "question": "结合背景：本人请求背景源？"},
                               ensure_ascii=False)}])
    own_run_id = (await send_route(client, session, "r5-own-run",
                                   "本人请求标记辰：请继续")).json()["id"]
    await wait_run(client, own_run_id, {"succeeded"})
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    own_user_message = next(m for m in conversation["messages"]
                            if m["role"] == "user" and m["run_id"] == own_run_id)
    own_assistant = next(m for m in conversation["messages"]
                         if m["role"] == "assistant" and m["run_id"] == own_run_id)
    # 撤权：本人消息仍可见（有权），助手回答已遮蔽
    await set_visibility(env["db"], "002", "restricted")
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    visible = next(m for m in conversation["messages"] if m["id"] == own_user_message["id"])
    assert "本人请求标记辰" in visible["content"]
    masked = next(m for m in conversation["messages"] if m["id"] == own_assistant["id"])
    assert "按源对象现行授权遮蔽" in masked["content"]
    # 引用本人请求消息 → 允许（不误拒）；模型实际收到
    await script(model, [
        {"content": json.dumps({"kind": "clarify", "question": "收到引用？"},
                               ensure_ascii=False)}])
    response = await send_route(client, session, "r5-own-ref", "引用我的那句",
                                references=[own_user_message["id"]])
    assert response.status_code == 202, response.text
    await wait_run(client, response.json()["id"], {"succeeded"})
    captured = await captured_model_requests(model)
    assert "本人请求标记辰" in json.dumps(captured[-1]["payload"]["messages"],
                                          ensure_ascii=False)
    # 引用同一运行的已遮蔽助手回答 → 拒绝且无新增请求
    count_before = len(await captured_model_requests(model))
    response = await send_route(client, session, "r5-own-ref-blocked", "引用那条回答",
                                references=[own_assistant["id"]])
    assert response.status_code == 422, response.text
    assert len(await captured_model_requests(model)) == count_before
    await set_visibility(env["db"], "002", "normal")
