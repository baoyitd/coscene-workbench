"""CF-WO-012 R2 整改（F04）：来源撤权时的动态错误文案——定向检查。

对应 R1 独立复验的表征探针 `test_characterize_unknown_tool_name_contains_
revoked_source`：模型把合成来源标记塞进**未注册工具名**，
旧实现将该动态文本拼入 `detail_safe=True` 文案，撤权后仍可从运行详情、会话读取
与页面找回读到。本文件是完整正向测试（原探针只断言泄漏存在）：

- F04-1（助手路径）：正常读取时运行级错误为宿主固定文案、动态名进 diagnostic
  （定位不丢失）；撤权后三个读取出口均无标记、固定安全定位仍可用、diagnostic
  一律遮蔽；审计留痕保留（运维通道，按现行规则）；恢复授权后随读取还原。
  失败即停、无候选/写入、无隐式重试语义不变。
- F04-2（共享 Agent 路径）：路由选择 nl_explain 场景后同一 validate() 拒绝点，
  撤权遮蔽同样生效（不只修助手单一入口）。
- F04-3（单元层）：SyntheticChatModel 的同类拼接点——detail 只保留固定文本与
  宿主登记允许集合，动态名进 diagnostic；已注册工具名（独立可信来源）的参数
  形态错误保持固定安全文案（记录信任边界，避免只针对单一标记硬编码）。
- F04-4（受理校验拼接分支）：选择场景后 validate_request 失败（草稿基于旧版本）
  ——运行级错误只保留宿主固定文案，拼接的校验详情进步骤 error（error_safe=False，
  撤权时保守遮蔽）与审计 diagnostic；确认语义不变（无候选）。CF-WO-013 W02 起
  旧草稿类拒绝的运行级固定文案即其原因与下一步（"草稿基于旧版本，请先在页面上
  核对最新数据后再提交…"，不含动态版本号），本测试断言随之更新（有意的行为
  变化，见 test_cf_wo_013.py）。

全部使用合成标记与本机模型替身；非真实模型、非真实凭据。
"""

from __future__ import annotations

import json

import pytest
from conftest import (captured_model_requests, doc_snapshot, new_session,
                      wait_run)
from test_assistant_wo012 import assist_step_of, script, select_call, send_assist
from test_nl_routing import select, send_route
from test_page_direct import DOC
from test_remediation_wo012_r1 import audit_run_failed, set_doc_sync

TOOL_MARK = "SYNTHETIC_R2_TOOLNAME_5KD"    # F04-1 来源内容合成标记（助手路径）
AGENT_MARK = "SYNTHETIC_R2_AGENTNAME_3WC"  # F04-2 来源内容合成标记（共享 Agent 路径）
UNIT_MARK = "SYNTHETIC_R2_UNIT_7ZB"        # F04-3 单元层合成标记


# ---------------------------------------------------------------- F04-1 助手路径

async def test_unknown_tool_name_masked_after_revocation_assist(review_model_env):
    """F04（合成反例，助手路径）：先获准读取 002，模型把 002 的合成标记放进
    未注册工具名——运行失败后撤权，运行详情/会话/页面找回均无标记；固定安全
    定位保留；恢复授权后随读取还原。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    set_doc_sync(env["db"], "002", "normal", note=TOOL_MARK)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"tool_calls": [{"name": TOOL_MARK, "arguments": {}}]},
    ])
    session = await new_session(client, "R2-F04-助手")
    run = await wait_run(client, await send_assist(
        client, session, "wo012-r2-f04", "请读取 002"), {"failed"})
    # 失败即停、无候选、无隐式重试（原语义不变）：恰好两次模型请求
    # （第一次读取 002 已执行；第二次返回未允许工具，执行前停止，无第三次）
    assert run["status"] == "failed" and run["action"] is None
    assert len(await captured_model_requests(model)) == 2
    # 正常读取：运行级错误为宿主固定文案，不再拼接模型提供的工具名；
    # 动态名脱敏后进 diagnostic（有用定位保留，可见）
    assert "未允许的工具" in run["error"]
    assert TOOL_MARK not in run["error"]
    step = assist_step_of(run)
    assert step["status"] == "failed" and step.get("error_safe") is True
    assert TOOL_MARK in step["diagnostic"]
    # 正常读取整体不受影响（002 的工具输出与 diagnostic 如实可见）
    assert TOOL_MARK in json.dumps(run, ensure_ascii=False)
    # 撤销 002 读取权限：三个读取出口均不得出现标记
    set_doc_sync(env["db"], "002", "restricted")
    detail = (await client.get(f"/api/runs/{run['id']}")).json()
    assert detail.get("derived_masked") is True and detail["status"] == "failed"
    assert TOOL_MARK not in json.dumps(detail, ensure_ascii=False), \
        "撤权后运行详情（错误/步骤 error/diagnostic）仍含来源标记"
    # 固定安全定位仍可用；error_safe 标记现在只落在真正固定的文案上
    assert "未允许的工具" in (detail.get("error") or "")
    assert detail["snapshot"].get("error_safe") is True
    masked_step = assist_step_of(detail)
    assert "遮蔽" in masked_step.get("diagnostic", "")
    tool_step = next(s for s in detail["steps"]
                     if s.get("tool") == "review_lab.read_document")
    assert tool_step["output"].get("masked") is True  # 既有工具输出遮蔽不回退
    # 会话读取与页面找回不绕过
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assert TOOL_MARK not in json.dumps(visible, ensure_ascii=False)
    recovery = await client.get(
        "/api/pages/review_lab.document/runs",
        params={"object_type": "review_lab.document", "object_id": DOC["id"]})
    assert recovery.status_code == 200, recovery.text
    assert TOOL_MARK not in json.dumps(recovery.json(), ensure_ascii=False)
    # 审计留痕保留（运维通道：无业务用户读取接口，按现行规则脱敏后留痕）
    assert TOOL_MARK in json.dumps(
        audit_run_failed(env["db"], run["id"]), ensure_ascii=False)
    # 恢复授权：按既有派生遮蔽语义随读取还原
    set_doc_sync(env["db"], "002", "normal")
    restored = (await client.get(f"/api/runs/{run['id']}")).json()
    assert not restored.get("derived_masked")
    assert TOOL_MARK in json.dumps(restored, ensure_ascii=False)


# ---------------------------------------------------------------- F04-2 共享 Agent 路径

async def test_unknown_tool_name_masked_after_revocation_route_agent(review_model_env):
    """F04（共享 Agent 路径）：路由选择 nl_explain 后，Agent 回合把来源标记放进
    未注册工具名——同一 validate() 拒绝点，撤权遮蔽对路由→场景 Agent 入口同样
    生效（不只修助手单一入口）。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    set_doc_sync(env["db"], "002", "normal", note=AGENT_MARK)
    await select(model, "review_lab.nl_explain", {},
                 {"tool_calls": [{"name": "review_lab__read_document",
                                 "arguments": {"id": "002"}}]},
                 {"tool_calls": [{"name": AGENT_MARK, "arguments": {}}]})
    session = await new_session(client, "R2-F04-Agent")
    run = await wait_run(client, await send_route(
        client, session, "wo012-r2-f04-agent", "解释资料"), {"failed"})
    # 恰好三次模型请求：路由选择、Agent 第一回合（读取 002）、第二回合（拒绝，
    # 执行前停止）——失败即停、无候选、无隐式重试
    assert run["status"] == "failed" and run["action"] is None
    assert len(await captured_model_requests(model)) == 3
    assert "未允许的工具" in run["error"] and AGENT_MARK not in run["error"]
    agent_step = next(s for s in run["steps"] if s.get("agent"))
    assert agent_step["status"] == "failed"
    assert AGENT_MARK in agent_step["diagnostic"]  # 正常读取定位保留
    # 撤权后：三个读取出口均无标记，固定安全定位保留
    set_doc_sync(env["db"], "002", "restricted")
    detail = (await client.get(f"/api/runs/{run['id']}")).json()
    assert detail.get("derived_masked") is True and detail["status"] == "failed"
    assert AGENT_MARK not in json.dumps(detail, ensure_ascii=False)
    assert "未允许的工具" in (detail.get("error") or "")
    masked_agent = next(s for s in detail["steps"] if s.get("agent"))
    assert "遮蔽" in masked_agent.get("diagnostic", "")
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assert AGENT_MARK not in json.dumps(visible, ensure_ascii=False)
    recovery = await client.get(
        "/api/pages/review_lab.document/runs",
        params={"object_type": "review_lab.document", "object_id": DOC["id"]})
    assert recovery.status_code == 200, recovery.text
    assert AGENT_MARK not in json.dumps(recovery.json(), ensure_ascii=False)
    # 恢复授权后随读取还原
    set_doc_sync(env["db"], "002", "normal")
    restored = (await client.get(f"/api/runs/{run['id']}")).json()
    assert not restored.get("derived_masked")
    assert AGENT_MARK in json.dumps(restored, ensure_ascii=False)


# ---------------------------------------------------------------- F04-3 单元层

def test_synthetic_model_dynamic_tool_name_not_in_safe_detail():
    """F04（单元层，SyntheticChatModel 同类拼接点）：未允许工具名（等效模型侧
    输出）不再进入 detail_safe 文案——detail 只保留固定文本与宿主登记允许集合，
    动态名进 diagnostic；已注册工具名的参数形态错误属独立可信来源，保持安全。"""
    from langchain_core.messages import HumanMessage

    from foundation.agents import SyntheticChatModel, mapped_tool_name
    from foundation.contracts import DomainError

    model = SyntheticChatModel(available={
        mapped_tool_name("review_lab.read_document"): "review_lab.read_document"})

    def generate(plan_tool: str, args):
        payload = {"role": "r", "goal": "g",
                   "tool_calls": [{"tool": plan_tool, "args": args}]}
        with pytest.raises(DomainError) as info:
            model._generate([HumanMessage(
                content=json.dumps(payload, ensure_ascii=False))])
        return info.value

    exc = generate(UNIT_MARK, {})
    assert exc.detail_safe is True
    assert UNIT_MARK not in exc.detail
    assert "未允许的工具" in exc.detail
    assert "review_lab__read_document" in exc.detail  # 宿主登记允许集合保留
    assert UNIT_MARK in (exc.diagnostic or "")

    # 信任边界：已注册工具名（通过允许集合校验，宿主登记标识）保持固定安全文案
    exc2 = generate("review_lab.read_document", "not-a-dict")
    assert exc2.detail_safe is True
    assert "工具参数必须是对象" in exc2.detail
    assert "review_lab.read_document" in exc2.detail


# ---------------------------------------------------------------- F04-4 受理校验拼接分支

async def test_acceptance_revalidation_error_splits_fixed_and_dynamic(review_model_env):
    """F04（从其他异常拼入的内容）：助手选择 propose 场景后受理校验失败（草稿
    基于旧版本）——运行级错误只保留宿主固定文案（error_safe 名副其实）；拼接的
    校验详情留在步骤 error（error_safe=False，撤权时保守遮蔽）与审计 diagnostic；
    确认语义不变（无候选、无写入）。CF-WO-013 W02：旧草稿类拒绝的宿主固定文案
    升级为其原因与下一步（仍不含动态版本号），正向断言见 test_cf_wo_013.py。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    # 1) 既有确认路径把 001 正式版本 v1→v2（确认语义不变的现场前提）
    session0 = await new_session(client, "R2-版本推进")
    response = await client.post(f"/api/sessions/{session0}/turns", json={
        "request_id": "wo012-r2-bump", "scene_id": "review_lab.suggest_note",
        "prompt": "版本推进", "page": doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    run0 = await wait_run(client, response.json()["id"], {"waiting_action"})
    outcome = await client.post(
        f"/api/actions/{run0['action']['id']}/decision", json={"decision": "confirm"})
    assert outcome.status_code == 200 and outcome.json()["status"] == "committed"
    saved = (await client.get("/api/business/documents/001")).json()
    assert saved["version"] == "2"
    # 2) 助手请求携带过期草稿基准（v1）+ 当前对象版本（v2）；模型选择 propose 场景
    page = doc_snapshot(note="旧基准草稿")
    page["object"]["version"] = "2"
    page["draft_base_version"] = "1"
    await script(model, [{"tool_calls": [select_call("review_lab.nl_propose_note")]}])
    session = await new_session(client, "R2-受理校验")
    run = await wait_run(client, await send_assist(
        client, session, "wo012-r2-stale", "按草稿形成修改候选", page=page), {"failed"})
    # 运行级错误：宿主固定文案；CF-WO-013 W02 起旧草稿类拒绝用其原因与下一步
    # 文案（仍固定安全，不含拼接的动态版本号）；无候选
    assert "草稿基于旧版本" in run["error"] and "核对最新数据" in run["error"]
    assert "未形成候选" in run["error"]
    assert "v1" not in run["error"] and "v2" not in run["error"]
    assert run["action"] is None
    # 步骤错误：完整定位保留（正常读取可见），且不再标记安全（撤权时保守遮蔽）
    step = assist_step_of(run)
    assert step["status"] == "failed" and step.get("error_safe") is False
    assert "草稿基于旧版本" in step["error"]
    # 审计留痕保留具体原因（维护者通道）
    rendered = json.dumps(audit_run_failed(env["db"], run["id"]), ensure_ascii=False)
    assert "草稿基于旧版本" in rendered
    # 业务数据未修改（版本推进后无新写入）
    after = (await client.get("/api/business/documents/001")).json()
    assert after["version"] == "2" and after["note"] == saved["note"]
