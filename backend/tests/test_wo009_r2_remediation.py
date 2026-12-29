"""CF-WO-009 R2 整改验证（本机合成，模型协议替身捕获实际下发）。

R2-01：领域可声明模型可见的工具用途与输入字段（properties/required），
标准 Agent 实际下发相应定义；review_lab.read_document / check_compliance
声明 id / note 必填；解释角色先读资料再按结果检查，可见结果来自真实工具
输出；缺失/非法参数由领域处理器明确失败、无业务写入。
deepseek-v4.1-flash 仅作本机替身标识核对协议下发，不是真实模型验证。
"""

from __future__ import annotations

import json

import pytest
import pytest_asyncio

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conftest import (INSTANCES, USERS, captured_model_requests, client_for,  # noqa: E402
                      create_instance_app, doc_snapshot, dsn, login,
                      new_session, wait_run)

ROUTE = "foundation.route"

# 本机替身标识：仅用于核对底座协议下发，不代表真实模型选型或验证结果
FLASH = "deepseek-v4.1-flash"


@pytest_asyncio.fixture
async def flash_model_env(db_names, model_standin):
    """review-lab 实例 + 独立模型协议替身；模型资源标识用 deepseek-v4.1-flash
    （本机替身标识），端点由服务端环境变量提供——核对底座下发的工具定义。"""
    import os
    os.environ["CF_MODEL_DEFAULT_URL"] = model_standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    binding = instance.models["default"].model_copy(update={"model": FLASH})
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


async def send_route(client, session: str, request_id: str, prompt: str):
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": ROUTE, "prompt": prompt,
        "page": doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def script(model, items: list[dict]):
    response = await model["client"].post("/test/script", json=items)
    assert response.status_code == 200, response.text


def tool_def(payload: dict, mapped: str) -> dict:
    found = next(t for t in payload["tools"] if t["function"]["name"] == mapped)
    return found["function"]


async def test_agent_tool_specs_reach_model_with_flash_id(flash_model_env):
    """R2-01：替身标识下，Agent 发给模型的工具定义含领域声明的用途、输入字段
    与必填项；模拟模型带字段调用读取→按回包检查→解释，可见结果来自真实工具
    输出；确认前业务事实不变。"""
    env = flash_model_env
    client, model = env["client"], env["model"]
    session = await new_session(client)
    # 路由选择解释场景；Agent 三回合：读取（带 id）→ 合规检查（带 note）→ 最终解释
    await script(model, [
        {"content": json.dumps({"kind": "select",
                                "scene_id": "review_lab.nl_explain",
                                "params": {}}, ensure_ascii=False)},
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "001"}}]},
        {"tool_calls": [{"name": "review_lab__check_compliance",
                         "arguments": {"note": "需要复核"}}]},
        {"content": "资料《合成资料 A》已有标题与备注；备注合规，无缺失风险"}])
    run_id = await send_route(client, session, "r2-explain-1", "解释当前资料")
    run = await wait_run(client, run_id, {"succeeded"})
    assert run["scene_id"] == "review_lab.nl_explain"
    assert "资料解释" in run["result"]["display"]
    assert "合成资料 A" in run["result"]["display"]
    # 可见结果来自真实工具输出（非模型臆造）：tool_results 为合成工具实际回包
    results = run["result"]["value"]["tool_results"]
    assert results["review_lab.read_document"]["title"] == "合成资料 A"
    assert results["review_lab.check_compliance"] == {"passed": True,
                                                       "length": 4}
    # 两个真实工具步骤以模型提供的字段执行成功
    tool_steps = [s for s in run["steps"] if s.get("tool")]
    assert [(s["tool"], s["status"]) for s in tool_steps] == [
        ("review_lab.read_document", "succeeded"),
        ("review_lab.check_compliance", "succeeded")]
    assert tool_steps[0]["input"] == {"id": "001"}
    assert tool_steps[1]["input"] == {"note": "需要复核"}  # 模型按声明字段给出的文本
    # 替身捕获：下发的工具定义含声明的用途、字段与必填项
    captured = await captured_model_requests(model)
    assert len(captured) == 4  # 路由 1 + Agent 3 轮（无隐式重试）
    agent_payload = captured[1]["payload"]
    assert agent_payload["model"] == FLASH
    # 恰为角色 ∩ 场景允许的两个工具，未多下发
    assert len(agent_payload["tools"]) == 2
    read_def = tool_def(agent_payload, "review_lab__read_document")
    assert "正式现状" in read_def["description"]
    assert read_def["parameters"]["properties"]["id"]["type"] == "string"
    assert read_def["parameters"]["required"] == ["id"]
    check_def = tool_def(agent_payload, "review_lab__check_compliance")
    assert "合规试算" in check_def["description"]
    assert check_def["parameters"]["properties"]["note"]["type"] == "string"
    assert check_def["parameters"]["required"] == ["note"]
    # 工具回包以 tool 角色进入下一轮（真实协议形态）
    assert "tool" in [m["role"] for m in captured[2]["payload"]["messages"]]
    # 只读场景：业务事实不变（无写入、无候选）
    doc = await client.get("/api/business/documents/001")
    assert doc.status_code == 200 and doc.json()["note"] == "原始备注"


async def test_missing_or_invalid_tool_args_fail_explicitly(flash_model_env):
    """R2-01：缺失必填字段 / 非法参数由领域处理器明确失败，运行失败、
    无业务写入；缺失 note 与不合规 note 两条反例同样停止。"""
    env = flash_model_env
    client, model = env["client"], env["model"]
    failures = [
        ("r2-miss-id", "review_lab__read_document", {},
         "缺少必填的资料编号 id"),
        ("r2-miss-note", "review_lab__check_compliance", {},
         "合规检查缺少待检查备注"),
        ("r2-bad-note", "review_lab__check_compliance", {"note": "内容含违禁词"},
         "合规检查未通过"),
    ]
    for request_id, mapped, args, reason in failures:
        session = await new_session(client)
        await script(model, [
            {"content": json.dumps({"kind": "select",
                                    "scene_id": "review_lab.nl_explain",
                                    "params": {}}, ensure_ascii=False)},
            {"tool_calls": [{"name": mapped, "arguments": args}]}])
        run_id = await send_route(client, session, request_id, "解释当前资料")
        run = await wait_run(client, run_id, {"failed"})
        detail = (run["error"] or "") + json.dumps(run["steps"], ensure_ascii=False)
        assert reason in detail
        # 失败步骤如实记录，未继续执行后续工具
        tool_steps = [s for s in run["steps"] if s.get("tool")]
        assert tool_steps and tool_steps[-1]["status"] == "failed"
        assert not any(s["status"] == "succeeded" for s in tool_steps)
        doc = await client.get("/api/business/documents/001")
        assert doc.json()["note"] == "原始备注", "业务事实不得变化"


def test_tool_model_spec_declared_and_default():
    """R2-01 单元层：领域声明 description/input_schema 时按声明下发；未声明的
    既有工具保持中性说明与开放对象参数（代码场景与确定性替身兼容不变）。"""
    from foundation.agents import GENERIC_TOOL_SCHEMA, tool_model_spec
    from foundation.contracts import Tool

    declared = Tool(id="review_lab.read_document", name="读取资料",
                    effect="read", entry="read_document",
                    description="读取资料的正式现状",
                    input_schema={"type": "object",
                                  "properties": {"id": {"type": "string"}},
                                  "required": ["id"],
                                  "additionalProperties": True})
    spec = tool_model_spec(declared)
    assert spec["description"] == "读取资料的正式现状"
    assert spec["input_schema"]["required"] == ["id"]
    plain = Tool(id="review_lab.read_report", name="读取报告",
                 effect="read", entry="read_report")
    spec = tool_model_spec(plain)
    assert spec["description"] == "领域步骤 review_lab.read_report"
    assert spec["input_schema"] == GENERIC_TOOL_SCHEMA


def test_tool_input_schema_contract_validation():
    """R2-01：input_schema 仅接受 object 形态（type/properties/required），
    非法声明在装配期明确拒绝，不做通用 Schema 平台。"""
    from foundation.contracts import Tool
    with pytest.raises(Exception):
        Tool(id="x.bad", name="坏", effect="read", entry="bad",
             input_schema={"type": "array"})
    with pytest.raises(Exception):
        Tool(id="x.bad2", name="坏", effect="read", entry="bad",
             input_schema={"type": "object", "properties": {"a": {}},
                           "required": "id"})
