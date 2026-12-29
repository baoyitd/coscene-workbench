"""CF-WO-012：自然协作中的候选生成与事实表达——定向检查。

- W01（候选不再等待额外模型回复）：模型经 select_scene 记录选择后 Agent 图立即
  结束——恰好一次模型请求；即使为"第二次请求"预置失败响应也不会被消费
  （合成探针形态：旧行为整运行失败无候选，新行为照常形成待确认候选）；
  同一条消息中的文字保留为前导说明（不并入候选消息，F02 语义不变）；无同消息
  文字时前导为空、流程照常；同轮多个不一致选择明确失败（不静默取第一个，
  任何选择都不执行、零写入），完全相同的重复选择按一次处理；同轮只读工具失败
  仍然失败即停（选择未被执行，无候选）。
- W02（领域事实与跨页历史表达）：报价领域已保存业务状态带语义（quote_view
  的 status_label、summarize_quotes 的 status_note、领域业务说明），真实进入
  模型输入与运行留痕；助手系统说明声明同会话跨页历史可用（带[来源:]标注）。
- W03（失败分类与用户可理解反馈）：超时/5xx 失败按类别给出用户可见文案
  （未完成、未形成候选、业务数据未修改、下一步），不把工具调用上限说成失败
  原因；原始异常摘要（脱敏）进入步骤留痕 diagnostic 供维护者定位；不隐式重试。

所有模型交互均为本机协议替身（合成数据，非真实模型）。
"""

from __future__ import annotations

import json
import os

from conftest import (INSTANCES, USERS, captured_model_requests, client_for,
                      create_instance_app, doc_snapshot, dsn, login, new_session,
                      wait_run)

ASSIST = "foundation.assist"


async def send_assist(client, session: str, request_id: str, prompt: str,
                      page: dict | None = None, delay_ms: int = 5):
    body = {"request_id": request_id, "scene_id": ASSIST, "prompt": prompt,
            "page": page or doc_snapshot(), "delay_ms": delay_ms}
    response = await client.post(f"/api/sessions/{session}/turns", json=body)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def quote_snapshot(discount: int = 12, version: str = "1") -> dict:
    return {"page_id": "pricing_lab.quote",
            "object": {"type": "pricing_lab.quote", "id": "Q101", "version": version},
            "draft": {"discount": discount}, "draft_base_version": version}


BOARD_SNAPSHOT = {"page_id": "pricing_lab.board", "object": None, "draft": {}}


async def script(model, items: list[dict]):
    response = await model["client"].post("/test/script", json=items)
    assert response.status_code == 200, response.text


def select_call(scene_id: str, params: dict | None = None) -> dict:
    return {"name": "select_scene",
            "arguments": {"scene_id": scene_id, "params": params or {}}}


def assist_step_of(run) -> dict:
    return next(s for s in run["steps"] if s.get("assist") == ASSIST)


# ---------------------------------------------------------------- W01 早终止

async def test_select_terminates_without_second_model_request(review_model_env):
    """W01（合成探针形态）：选择记录后图立即结束——恰好一次模型请求；
    为"第二次请求"预置的 500 不被消费，候选照常形成（旧行为在此整运行失败）。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    before = (await client.get("/api/business/documents/001")).json()
    await script(model, [
        {"tool_calls": [select_call("review_lab.nl_propose_note")],
         "content": "建议按草稿形成备注候选，仍需你确认。"},
        {"http_error": 500}])  # 旧行为的第二次请求会命中它；新行为不发出
    run = await wait_run(client, await send_assist(
        client, session, "wo012-w01-early", "按草稿形成修改候选"), {"waiting_action"})
    captured = await captured_model_requests(model)
    assert len(captured) == 1, "选择记录后仍发出了额外模型请求"
    decision = assist_step_of(run)["decision"]
    assert decision["kind"] == "select" and decision["early_terminated"] is True
    assert decision["selections_recorded"] == 1
    # 同一条消息中的文字保留为前导说明（证据），不并入候选消息（F02 不变）
    assert decision["preamble_preview"].startswith("建议按草稿形成备注候选")
    last = (await client.get(f"/api/sessions/{session}")).json()["messages"][-1]
    assert "建议按草稿形成备注候选" not in last["content"]
    # 候选与确认语义不变：确认前零写入，确认后领域规则保存并回读
    action = run["action"]
    assert action["status"] == "pending"
    assert action["payload"]["note"] == "[审阅建议] 需要复核"
    assert (await client.get("/api/business/documents/001")).json() == before
    decision_response = await client.post(
        f"/api/actions/{action['id']}/decision", json={"decision": "confirm"})
    assert decision_response.status_code == 200, decision_response.text
    saved = (await client.get("/api/business/documents/001")).json()
    assert saved["note"] == "[审阅建议] 需要复核" and saved["version"] != before["version"]


async def test_select_without_same_message_text(review_model_env):
    """W01：选择消息没有文字内容——前导为空，候选流程照常（不要求补充说明）。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    await script(model, [{"tool_calls": [select_call("review_lab.nl_propose_note")]}])
    run = await wait_run(client, await send_assist(
        client, session, "wo012-w01-notext", "按草稿形成修改候选"), {"waiting_action"})
    decision = assist_step_of(run)["decision"]
    assert decision["early_terminated"] is True
    assert decision["preamble_preview"] is None
    assert run["action"]["payload"]["note"] == "[审阅建议] 需要复核"
    assert len(await captured_model_requests(model)) == 1


async def test_inconsistent_double_selection_fails_clearly(review_model_env):
    """W01（行为变化点）：同轮两个不一致选择——明确失败，不静默取第一个；
    任何选择都不执行，无候选、零写入。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    before = (await client.get("/api/business/documents/001")).json()
    await script(model, [{"tool_calls": [
        select_call("review_lab.nl_propose_note"),
        select_call("review_lab.nl_propose_note", {"note": "另一个目标"})]}])
    run = await wait_run(client, await send_assist(
        client, session, "wo012-w01-double", "按草稿形成修改候选"), {"failed"})
    assert "不一致" in run["error"] and "均未执行" in run["error"]
    assert run["action"] is None
    host_steps = [s for s in run["steps"] if s.get("host_tool") == "select_scene"]
    assert len(host_steps) == 2  # 两次记录都留痕（证据），但都未执行
    assert (await client.get("/api/business/documents/001")).json() == before
    # 失败对用户可见（会话消息），且只有选择这一次模型请求
    last = (await client.get(f"/api/sessions/{session}")).json()["messages"][-1]
    assert "处理失败" in last["content"] and "不一致" in last["content"]
    assert len(await captured_model_requests(model)) == 1


async def test_identical_duplicate_selection_treated_once(review_model_env):
    """W01：同轮完全相同的重复选择按一次处理——候选照常形成，次数留痕。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    await script(model, [{"tool_calls": [
        select_call("review_lab.nl_propose_note"),
        select_call("review_lab.nl_propose_note")]}])
    run = await wait_run(client, await send_assist(
        client, session, "wo012-w01-dup", "按草稿形成修改候选"), {"waiting_action"})
    decision = assist_step_of(run)["decision"]
    assert decision["selections_recorded"] == 2 and decision["early_terminated"] is True
    assert run["action"]["payload"]["note"] == "[审阅建议] 需要复核"
    assert len(await captured_model_requests(model)) == 1


async def test_terminate_round_tool_failure_stops_run(review_model_env):
    """W01：终止工具与只读工具同轮、只读工具失败——失败即停，选择未被执行，
    无候选、零写入（早终止不放松失败语义）。"""
    import psycopg

    from conftest import sync_dsn
    env = review_model_env
    client, model = env["client"], env["model"]
    marker = "SYNTHETIC_RESTRICTED_WO012"
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET visibility='restricted', note=%s"
                   " WHERE id='002'", (marker,))
    session = await new_session(client)
    before = (await client.get("/api/business/documents/001")).json()
    await script(model, [{"tool_calls": [
        {"name": "review_lab__read_document", "arguments": {"id": "002"}},  # 受限对象
        select_call("review_lab.nl_propose_note")]}])
    run = await wait_run(client, await send_assist(
        client, session, "wo012-w01-toolfail", "读取 002 并形成候选"), {"failed"})
    assert run["action"] is None
    assert (await client.get("/api/business/documents/001")).json() == before
    # 受限内容不进入模型请求或运行留痕（F01 语义在早终止下不变）
    assert marker not in json.dumps(
        await captured_model_requests(model), ensure_ascii=False)
    assert marker not in json.dumps(run, ensure_ascii=False)


# ---------------------------------------------------------------- W02 事实表达

async def test_quote_status_semantics_reach_model_input(pricing_model_env):
    """W02：报价对象事实携带已保存业务状态语义（status_label），真实进入模型
    输入；领域业务说明解释 draft/reviewed 的含义。"""
    client, model = pricing_model_env["client"], pricing_model_env["model"]
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "wo012-w02-facts", "当前报价毛利怎么样",
        page=quote_snapshot()), {"succeeded"})
    first = (await captured_model_requests(model))[0]["payload"]
    messages = json.dumps(first["messages"], ensure_ascii=False)
    assert "status_label" in messages and "已保存的业务状态" in messages
    system = first["messages"][0]["content"]
    assert "draft=草稿" in system  # 领域业务说明随系统消息下发
    # 工具输出（进入回答与留痕）同样携带语义
    read_step = next(s for s in run["steps"] if s.get("tool") == "pricing_lab.read_quote")
    label = read_step["output"]["status_label"]
    assert "已保存的业务状态" in label and "尚未保存的编辑内容" in label


async def test_summarize_status_note(pricing_model_env):
    """W02：汇总工具的 by_status 附状态语义说明（status_note）。"""
    client, model = pricing_model_env["client"], pricing_model_env["model"]
    session = await new_session(client)
    run = await wait_run(client, await send_assist(
        client, session, "wo012-w02-summary", "汇总报价", page=BOARD_SNAPSHOT),
        {"succeeded"})
    summary_step = next(s for s in run["steps"]
                        if s.get("tool") == "pricing_lab.summarize_quotes")
    note = summary_step["output"]["status_note"]
    assert "已保存的业务状态" in note and "draft=草稿" in note
    # 汇总结果真实进入回答（替身回显）
    assert "status_note" in run["result"]["display"] or "草稿" in run["result"]["display"]


async def test_cross_page_history_rule_declared(review_model_env):
    """W02：助手系统说明声明同会话跨页历史（带[来源:]标注）可用，
    不得声称无法访问。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    await script(model, [{"content": "好的，先说明你需要什么。"}])
    await wait_run(client, await send_assist(
        client, session, "wo012-w02-history", "帮我看看这份资料"), {"succeeded"})
    system = (await captured_model_requests(model))[0]["payload"]["messages"][0]["content"]
    assert "[来源:" in system and "不同页面" in system and "不得声称无法访问" in system


# ---------------------------------------------------------------- W03 失败表达

async def test_timeout_failure_user_visible_classification(db_names, model_standin):
    """W03：模型超时——用户可见文案说明超时类别、未完成、无候选、无业务修改与
    下一步；不把工具调用上限说成失败原因；原始摘要（脱敏）入步骤 diagnostic；
    恰好一次请求（不隐式重试）。"""
    os.environ["CF_MODEL_DEFAULT_URL"] = model_standin["base"]
    try:
        instance, root = INSTANCES[0]
        binding = instance.models["default"].model_copy(update={"timeout_ms": 200})
        instance = instance.model_copy(update={"models": {"default": binding}})
        app = create_instance_app(instance, root, dsn(db_names()), synthetic_users=USERS)
        async with app.router.lifespan_context(app):
            client = await client_for(app)
            await login(client, "alice")
            session = await new_session(client)
            await script(model_standin, [{"timeout_ms": 5000}])  # 替身延迟注入
            run = await wait_run(client, await send_assist(
                client, session, "wo012-w03-timeout", "解释一下当前资料"), {"failed"})
    finally:
        os.environ.pop("CF_MODEL_DEFAULT_URL", None)
    error = run["error"]
    assert "超时" in error
    assert "未形成候选" in error and "业务数据未修改" in error
    assert "工具调用上限" not in error, "把工具调用上限说成了超时原因"
    # 原始异常摘要只入留痕（diagnostic），不进用户可见文案
    step = assist_step_of(run)
    assert step["status"] == "failed" and "Timeout" in step["diagnostic"]
    assert "Timeout" not in error and "APITimeoutError" not in error
    # 失败对用户可见（会话消息），且只有一次模型请求（不隐式重试）
    last = (await client.get(f"/api/sessions/{session}")).json()["messages"][-1]
    assert "处理失败" in last["content"] and "超时" in last["content"]
    assert len(await captured_model_requests(model_standin)) == 1


async def test_http_500_failure_text_and_diagnostic(review_model_env):
    """W03：5xx——文案说明不可用类别与结果（无候选、无业务修改），不出现
    工具调用上限样板；diagnostic 留痕供维护者定位。"""
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    await script(model, [{"http_error": 500}])
    run = await wait_run(client, await send_assist(
        client, session, "wo012-w03-500", "解释一下当前资料"), {"failed"})
    error = run["error"]
    assert "不可用" in error and "HTTP 500" in error
    assert "未形成候选" in error and "业务数据未修改" in error
    assert "工具调用上限" not in error
    step = assist_step_of(run)
    assert step["status"] == "failed" and step["diagnostic"]
    assert len(await captured_model_requests(model)) == 1  # 不隐式重试
