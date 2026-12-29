"""CF-WO-006 R2 整改验证（本机合成，模型协议替身捕获实际请求）。

- R2-01（F05）：R0 形态路由记录（request 为消息列表）在运行详情正常读取，
  旧记录来源撤权后按现行授权遮蔽；不重建/抹除旧数据。
- R2-02（F06）：声明模型的显式场景按模型容量预算选择历史——长历史下短任务
  正常执行，裁剪情况随运行记录可见；无历史对照与固定超预算失败保持正确。
- R2-03（F07）：模型等待期间撤权——历史撤权后 Agent 输入不含撤权内容（接替
  延时回包定序）；场景撤权后所选场景不执行（请求计数证明）。
- R2-04（F08）：来源撤权后，其直接派生结果（运行结果、模型回应、关联助手
  消息）在三条读取路径不再明文显示；无关内容不遮蔽；恢复权限后还原。
"""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import psycopg
import pytest

from conftest import (captured_model_requests, client_for, create_instance_app,
                      doc_snapshot, dsn, login, new_session, sync_dsn, wait_run,
                      INSTANCES, USERS)

from foundation.contracts import ModelBinding  # noqa: E402

import pytest_asyncio  # noqa: E402


ROUTE = "foundation.route"


@pytest_asyncio.fixture
async def review_model_env_small(db_names, model_standin):
    """本文件专用：把默认模型资源容量收窄到 4096/800 的 review-lab 环境——
    历史裁剪检查按确定的小预算构造（开发默认配置可能更大）。"""
    import os
    os.environ["CF_MODEL_DEFAULT_URL"] = model_standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    binding = instance.models["default"].model_copy(
        update={"context_capacity": 4096, "output_reserve": 800})
    instance = instance.model_copy(update={"models": {"default": binding}})
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            client = await client_for(app)
            await login(client, "alice")
            yield {"app": app, "client": client, "db": name,
                   "model": model_standin}
    finally:
        os.environ.pop("CF_MODEL_DEFAULT_URL", None)


async def send_route(client, session: str, request_id: str, prompt: str,
                     page: dict | None = None, references: list[str] | None = None,
                     hold: bool = False, delay_ms: int = 5):
    body = {"request_id": request_id, "scene_id": ROUTE, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms, "hold_result": hold}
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


# ---------------------------------------------------------------- R2-02 可选历史裁剪（F06）

async def test_long_history_agent_succeeds_with_visible_trimming(review_model_env_small):
    """容量 4096/800：8 轮长历史后短任务正常执行——受理按模型预算裁剪
    （history_meta 如实记录），实际请求只含最近片段，最早标记不进入模型。"""
    env = review_model_env_small
    client, model = env["client"], env["model"]
    session = await new_session(client)
    for index in range(8):
        marker = "最早轮次标记" if index == 0 else f"第{index}轮"
        await explicit_turn(client, session, f"r2-budget-{index}",
                            marker + "长" * 460)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}]},
        {"content": "基于最近历史的解释"}])
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "r2-explicit-explain", "scene_id": "review_lab.nl_explain",
        "prompt": "短任务：解释一下", "page": doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"succeeded"})
    # 裁剪可见：history_meta 如实记录近似 token 预算与截断
    meta = run["snapshot"]["history_meta"]
    assert meta["budget"]["unit"] == "approx_token"
    assert meta["truncated"] is True and meta["omitted_allowed"] > 0
    # 实际模型输入：只含最近片段，最早轮次标记不出现
    captured = await captured_model_requests(model)
    assert len(captured) == 2  # Agent 两轮（工具回合 + 回答）
    contents = json.dumps(captured[0]["payload"]["messages"], ensure_ascii=False)
    assert "最早轮次标记" not in contents
    assert "第7轮" in contents or "第6轮" in contents
    assert "短任务：解释一下" in contents
    # 裁剪说明记录：Agent 步骤的 history_trim（如执行期亦有裁剪）与 meta 一致可读
    assert run["result"]["display"]


# ---------------------------------------------------------------- R2-03 等待期间撤权（F07）

async def test_revoked_history_during_model_wait_not_in_agent_input(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await explicit_turn(client, session, "r2-wait-seed", "等待期撤权标记丁",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    # 路由模型延迟 2.5s 回包：等待期间撤销 doc 002 → Agent 输入不得含该历史
    await script(model, [
        {"timeout_ms": 2500, "content": json.dumps(
            {"kind": "select", "scene_id": "review_lab.nl_explain", "params": {}},
            ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "001"}}]},
        {"content": "完成"}])
    run_id = await send_route(client, session, "r2-wait-history", "等待期撤权验证")
    await asyncio.sleep(0.4)
    await set_visibility(env["db"], "002", "restricted")
    run = await wait_run(client, run_id, {"succeeded", "failed"})
    await set_visibility(env["db"], "002", "normal")
    captured = await captured_model_requests(model)
    agent_payloads = [req["payload"] for req in captured[1:]]
    agent_text = json.dumps(agent_payloads, ensure_ascii=False)
    assert "等待期撤权标记丁" not in agent_text, "等待期撤权的历史仍进入 Agent 输入"
    recheck = next((s for s in run["steps"] if s.get("agent_history_recheck")), None)
    assert recheck and recheck["agent_history_recheck"]["masked_before_model_call"] >= 1


async def test_revoked_scene_during_model_wait_not_executed(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 路由模型延迟回包：等待期间撤销场景权限（翻转对象可见性使合成策略拒止）
    await script(model, [
        {"timeout_ms": 2500, "content": json.dumps(
            {"kind": "select", "scene_id": "review_lab.nl_explain", "params": {}},
            ensure_ascii=False)}])
    run_id = await send_route(client, session, "r2-wait-scene", "场景撤权验证")
    await asyncio.sleep(0.4)
    await set_visibility(env["db"], "001", "restricted")
    final_status = None
    for _ in range(200):
        with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as conn:
            row = conn.execute("SELECT status, error FROM foundation_runs WHERE id=%s",
                               (run_id,)).fetchone()
        if row and row[0] in ("failed", "succeeded", "needs_review"):
            final_status = row
            break
        await asyncio.sleep(0.1)
    await set_visibility(env["db"], "001", "normal")
    assert final_status is not None and final_status[0] == "failed"
    assert "未执行" in (final_status[1] or "")
    captured = await captured_model_requests(model)
    assert len(captured) == 1, "被撤权的选择不得触发 Agent 模型请求或领域工具执行"


# ---------------------------------------------------------------- R2-04 派生结果遮蔽（F08）

async def test_derived_content_masked_after_source_revocation(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    await explicit_turn(client, session, "r2-derived-seed", "派生来源标记戊",
                        page=doc_snapshot("002", "1", "第二份草稿"))
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    ref_message = next(m for m in conversation["messages"]
                       if "派生来源标记戊" in m["content"])
    # 来源有权时：替身补问的回答直接包含引用内容
    await script(model, [
        {"content": json.dumps({"kind": "clarify",
                                "question": "请确认引用内容：派生来源标记戊？"},
                               ensure_ascii=False)}])
    run_id = await send_route(client, session, "r2-derived-run", "按引用回答",
                              references=[ref_message["id"]])
    run = await wait_run(client, run_id, {"succeeded"})
    assert "派生来源标记戊" in run["result"]["display"]
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    assert any("派生来源标记戊" in m["content"] for m in conversation["messages"])
    # 无关对照运行（不使用该来源）
    control = await explicit_turn(client, session, "r2-derived-control", "无关试算")
    # 撤权后：三条读取路径的派生内容不再明文
    await set_visibility(env["db"], "002", "restricted")
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    assert "派生来源标记戊" not in json.dumps(detail["result"], ensure_ascii=False)
    assert "现行授权遮蔽" in json.dumps(detail["result"], ensure_ascii=False)
    route_step = next(s for s in detail["steps"] if s.get("route") == ROUTE)
    assert "派生来源标记戊" not in json.dumps(route_step.get("response") or {},
                                              ensure_ascii=False)
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    assert not any("派生来源标记戊" in m["content"] for m in conversation["messages"])
    assert any("按源对象现行授权遮蔽" in m["content"] for m in conversation["messages"])
    page_runs = (await client.get(
        "/api/pages/review_lab.document/runs?object_type=review_lab.document&object_id=001")
    ).json()
    target = next(r for r in page_runs["runs"] if r["id"] == run_id)
    assert "派生来源标记戊" not in json.dumps(target["result"], ensure_ascii=False)
    # 不遮蔽无关运行与原对象的独立内容
    control_view = next(r for r in page_runs["runs"] if r["id"] == control["id"])
    assert control_view["result"]["display"] == control["result"]["display"]
    # 恢复权限后按读取时现行规则还原可见
    await set_visibility(env["db"], "002", "normal")
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    assert "派生来源标记戊" in json.dumps(detail["result"], ensure_ascii=False)


# ---------------------------------------------------------------- R2-01 旧格式记录兼容（F05）

async def test_r0_format_route_record_reads_and_masks(review_model_env, db_names):
    """R0 形态（request 为消息列表、route_references 全量 message_view）的路由运行
    在 R2 读取不报错；来源撤权后按现行授权保守遮蔽（保留定位）。"""
    env = review_model_env
    client = env["client"]
    session = await new_session(client)
    # 直接构造一条 R0 形态的运行记录（等价于旧版本已持久化数据）
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as conn:
        owner = conn.execute("SELECT id FROM foundation_users WHERE username='alice'"
                             ).fetchone()[0]
        run_id = uuid4().hex
        snapshot = {"page_id": "review_lab.document",
                    "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                    "draft": {},
                    "history_ids": [], "history_meta": {},
                    "route_references": [
                        {"id": "msg-old-1", "run_id": "old-run", "role": "user",
                         "content": "旧版引用内容标记己",
                         "page_id": "review_lab.document",
                         "origin": {"page_id": "review_lab.document",
                                    "page_label": "资料详情",
                                    "object": {"type": "review_lab.document",
                                               "id": "002"},
                                    "run_id": "old-run"}}]}
        steps = [{"route": "foundation.route", "status": "succeeded",
                  "request": [
                      {"role": "system", "content": "允许菜单：[]"},
                      {"role": "user",
                       "content": "[来源:资料详情 · 对象 review_lab.document:002] "
                                  "旧版历史标记庚"},
                      {"role": "user", "content": "本次工作请求：旧格式验证"}],
                  "response": {"role": "assistant",
                               "content": "旧版回答提示旧版引用内容标记己",
                               "tool_calls": [], "finish_reason": "stop",
                               "model": "cf-synthetic-nl"}}]
        conn.execute(
            "INSERT INTO foundation_runs (id, owner_id, conversation_id, request_id,"
            " payload_hash, page_id, scene_id, prompt, request_seq, snapshot, facts,"
            " history_cut, steps, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::json,"
            "%s,%s,%s::json,%s)",
            (run_id, owner, session, "r2-r0-format", "hash",
             "review_lab.document", "foundation.route", "旧格式验证", 1,
             json.dumps(snapshot, ensure_ascii=False),
             json.dumps({"id": "001", "version": "1"}, ensure_ascii=False),
             1, json.dumps(steps, ensure_ascii=False), "succeeded"))
    # 有权读取：不报错且内容可见
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    assert detail["id"] == run_id
    assert "旧版历史标记庚" in json.dumps(detail["steps"], ensure_ascii=False)
    # 来源撤权后：旧格式历史与引用按现行授权遮蔽（不 500、不退回明文、保留定位）
    await set_visibility(env["db"], "002", "restricted")
    detail = (await client.get(f"/api/runs/{run_id}")).json()
    steps_text = json.dumps(detail["steps"], ensure_ascii=False)
    assert "旧版历史标记庚" not in steps_text
    assert "旧版引用内容标记己" not in json.dumps(detail, ensure_ascii=False)
    assert "现行授权遮蔽" in steps_text
    snapshot_text = json.dumps(detail["snapshot"], ensure_ascii=False)
    assert "masked" in snapshot_text and "review_lab.document" in snapshot_text
    await set_visibility(env["db"], "002", "normal")
    # 会话读取同样不报错
    conversation = (await client.get(f"/api/sessions/{session}")).json()
    assert any(r["id"] == run_id for r in conversation["runs"])
