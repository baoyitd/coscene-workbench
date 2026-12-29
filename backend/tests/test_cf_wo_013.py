"""CF-WO-013：报价汇总的业务事实依据与旧草稿拒绝的对话反馈——定向检查。

W01（报价汇总必须有业务事实依据）：
- summarize_quotes 新增可核验毛利事实：risk 保留既有"折后价低于成本"含义
  （消费者兼容）；low_margin 按领域既有阈值（200 分）另行给出"折后毛利低于
  200 分（毛利过薄）"——可能仍不低于成本，与 risk 是两个可区分事实，不混作
  一个指标；margins 给出各报价折后毛利（分）供核验；margin_note/status_note
  随结果澄清语义（reviewed 仅是已审阅标记，本领域没有审批通过状态）。
- 合成数据覆盖：毛利 100 分（未低于成本）、毛利恰 200 分（阈值边界，不算
  过薄）、低于成本样本、既有无风险种子样本。
- 上述事实与语义真实进入模型输入（协议替身捕获），来源照旧记录且 _sources
  不透传模型。

W02（012-F05，旧草稿被拒绝时对话说明原因与下一步）：
- 助手/路由在模型选择场景后因旧草稿（draft_base_version 与当前正式版本
  不一致）拒绝时，运行级错误与会话消息为宿主固定安全文案：原因（草稿基于
  旧版本）＋下一步（核对最新数据后再提交）＋结果（未形成候选、正式业务数据
  未修改），不含动态版本号；detail_safe 名副其实（撤权后定位仍可用）。
- 版本号等定位保留在步骤 error（error_safe=False，撤权遮蔽）与审计
  diagnostic（维护者通道不变）；受理同步响应保留详细文案（回归）；撤权
  遮蔽、失败即停、无候选/无写入语义不变。

所有模型交互均为本机协议替身（合成数据，非真实模型）。
"""

from __future__ import annotations

import json

import psycopg
from conftest import (captured_model_requests, doc_snapshot, new_session,
                      sync_dsn, wait_run)
from test_assistant_wo012 import (BOARD_SNAPSHOT, assist_step_of, script,
                                  select_call, send_assist)
from test_nl_routing import select, send_route
from test_remediation_wo012_r1 import audit_run_failed, set_doc_sync

ASSIST = "foundation.assist"

# 合成样本（W01 要求的覆盖形态）：
# Q103 毛利 100 分且不低于成本（过薄但不是 risk）；Q104 折后价低于成本
# （risk，同时必然过薄）；种子 Q101 毛利 1800、Q102 毛利恰 200（阈值边界，
# 不算过薄）；Q901 为新增薄毛利样例，其余新增样例毛利健康。
SYNTH_QUOTES = [
    ("Q103", "华北市直", 8000, 7500, 5, "draft"),    # final 7600, margin 100
    ("Q104", "西南经销", 8000, 7800, 10, "reviewed"),  # final 7200 < cost 7800
]


def upsert_quote_sync(db_name: str, quote_id: str, channel: str,
                      base_price: int, cost: int, discount: int,
                      status: str) -> None:
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as db:
        db.execute(
            "INSERT INTO pricing_lab_quotes"
            " (id, revision, channel, base_price, cost, discount, status)"
            " VALUES (%s, 1, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET base_price = EXCLUDED.base_price,"
            " cost = EXCLUDED.cost, discount = EXCLUDED.discount,"
            " status = EXCLUDED.status",
            (quote_id, channel, base_price, cost, discount, status))


async def run_board_summary(client, session: str, request_id: str) -> dict:
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "pricing_lab.board_summary",
        "prompt": "看板汇总", "page": BOARD_SNAPSHOT, "delay_ms": 5})
    assert response.status_code == 202, response.text
    return await wait_run(client, response.json()["id"], {"succeeded"})


# ---------------------------------------------------------------- W01 汇总事实

async def test_summarize_margin_facts_and_semantics(pricing_model_env):
    """W01：插入毛利 100 分（未低于成本）与低于成本样本后，看板汇总给出两个
    可区分事实与可核验数值；边界 200 分不算过薄；display 措辞与字段语义一致
    （不再把 risk 笼统说成"毛利风险"）。"""
    client = pricing_model_env["client"]
    for row in SYNTH_QUOTES:
        upsert_quote_sync(pricing_model_env["db"], *row)
    session = await new_session(client, "W01-汇总")
    run = await run_board_summary(client, session, "wo013-w01-facts")
    value = run["result"]["value"]
    # risk 保留既有含义：仅低于成本的样本
    assert value["risk"] == ["Q104"]
    # low_margin 按既有阈值（<200 分）：Q103/Q901 的 100 与 Q104 的 -600 入选；恰 200 分不算
    assert value["low_margin"] == ["Q103", "Q104", "Q901"]
    assert value["margins"] == {"Q101": 1800, "Q102": 200, "Q103": 100,
                                "Q104": -600, "Q901": 100, "Q902": 3400,
                                "Q903": 1880, "Q904": 1780}
    # 语义注记随结果提供：两个事实的区分、阈值可核验、不是审批结论；
    # reviewed 仅是已审阅标记（本领域没有审批通过状态）
    assert "低于成本" in value["margin_note"] and "200" in value["margin_note"]
    assert "审批" in value["margin_note"]
    assert "不得说成审批通过" in value["status_note"]
    # display 措辞与字段语义一致
    display = run["result"]["display"]
    assert "低于成本报价：Q104" in display and "毛利过薄" in display
    assert "Q103" in display and "毛利风险" not in display
    # 只读语义不变：无候选、无写入
    assert run["action"] is None
    quotes = (await client.get("/api/business/quotes")).json()
    assert {q["id"]: q["discount"] for q in quotes} == {
        "Q101": 10, "Q102": 5, "Q103": 5, "Q104": 10,
        "Q901": 14, "Q902": 10, "Q903": 12, "Q904": 8}


async def test_seed_quotes_no_loss_uses_accurate_wording(pricing_model_env):
    """W01：种子均不低于成本，Q901 毛利 100 分属于过薄；
    display 应区分无低于成本报价与毛利过薄，不混淆风险口径。"""
    client = pricing_model_env["client"]
    session = await new_session(client, "W01-种子")
    run = await run_board_summary(client, session, "wo013-w01-seed")
    value = run["result"]["value"]
    assert value["risk"] == [] and value["low_margin"] == ["Q901"]
    assert value["margins"] == {"Q101": 1800, "Q102": 200, "Q901": 100,
                                "Q902": 3400, "Q903": 1880, "Q904": 1780}
    display = run["result"]["display"]
    assert "无低于成本报价" in display and "毛利风险" not in display


async def test_margin_facts_reach_model_input_with_sources(pricing_model_env):
    """W01：上述事实与语义真实进入模型输入（替身协议捕获）——工具结果含
    low_margin/margins/margin_note 与 reviewed 语义，系统说明含领域专业说明；
    _sources 不透传模型，来源照旧随运行快照记录（撤权判定边界不回退）。"""
    env = pricing_model_env
    client, model = env["client"], env["model"]
    for row in SYNTH_QUOTES:
        upsert_quote_sync(env["db"], *row)
    session = await new_session(client, "W01-模型输入")
    run = await wait_run(client, await send_assist(
        client, session, "wo013-w01-model", "看看各渠道报价的情况",
        page=BOARD_SNAPSHOT), {"succeeded"})
    captured = await captured_model_requests(model)
    assert captured, "替身未收到模型请求"
    messages = captured[-1]["payload"]["messages"]
    system = messages[0]["content"]
    assert "不得把 reviewed 说成审批通过" in system
    assert "low_margin" in system and "margins" in system
    tool_contents = [m.get("content") or "" for m in messages
                     if m.get("role") == "tool"]
    summary = next(c for c in tool_contents if "low_margin" in c)
    payload = json.loads(summary)
    assert payload["risk"] == ["Q104"] and payload["low_margin"] == ["Q103", "Q104", "Q901"]
    assert payload["margins"]["Q103"] == 100 and payload["margins"]["Q102"] == 200
    assert "不得说成审批通过" in payload["status_note"]
    assert "_sources" not in summary, "_sources 被透传给了模型"
    # 宿主侧来源记录照旧（聚合工具逐一列出实际读取的报价）
    detail = (await client.get(f"/api/runs/{run['id']}")).json()
    sources = detail["snapshot"].get("tool_sources") or []
    assert {"type": "pricing_lab.quote", "id": "Q103"} in sources
    assert {"type": "pricing_lab.quote", "id": "Q104"} in sources


# ---------------------------------------------------------------- W02 旧草稿反馈

async def _bump_doc_version(client, env, request_id: str) -> dict:
    """既有确认路径把 001 正式版本 v1→v2（旧草稿拒绝的现场前提）。"""
    session = await new_session(client, "W02-版本推进")
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "review_lab.suggest_note",
        "prompt": "版本推进", "page": doc_snapshot(), "delay_ms": 5})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"waiting_action"})
    outcome = await client.post(
        f"/api/actions/{run['action']['id']}/decision", json={"decision": "confirm"})
    assert outcome.status_code == 200 and outcome.json()["status"] == "committed"
    return (await client.get("/api/business/documents/001")).json()


def _stale_page() -> dict:
    page = doc_snapshot(note="旧基准草稿")
    page["object"]["version"] = "2"
    page["draft_base_version"] = "1"
    return page


async def test_stale_draft_assist_feedback(review_model_env):
    """W02（012-F05 形态，助手路径）：旧草稿被拒——运行级错误与会话消息说明
    原因（草稿基于旧版本）、下一步（核对最新数据后再提交）与结果（未形成候选、
    正式数据未修改），不含动态版本号；固定安全标记名副其实（撤权后定位仍
    可用、动态详情照旧遮蔽）；步骤 error 与审计 diagnostic 保留版本号定位；
    无候选、无写入。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    saved = await _bump_doc_version(client, env, "wo013-w02-bump-a")
    await script(model, [{"tool_calls": [select_call("review_lab.nl_propose_note")]}])
    session = await new_session(client, "W02-助手旧草稿")
    run = await wait_run(client, await send_assist(
        client, session, "wo013-w02-stale", "按草稿形成修改候选",
        page=_stale_page()), {"failed"})
    # 运行级：原因＋下一步＋结果，宿主固定文案（无动态版本号）
    error = run["error"]
    assert "草稿基于旧版本" in error and "核对最新数据" in error
    assert "未形成候选" in error and "正式业务数据未修改" in error
    assert "v1" not in error and "v2" not in error
    assert run["action"] is None
    # 会话消息（对话反馈）同样可见原因与下一步
    visible = (await client.get(f"/api/sessions/{session}")).json()
    last = visible["messages"][-1]["content"]
    assert "草稿基于旧版本" in last and "核对最新数据" in last
    # 步骤 error 保留完整定位（正常读取可见，含版本号；不标安全）
    step = assist_step_of(run)
    assert step["status"] == "failed" and step.get("error_safe") is False
    assert "草稿基于旧版本（v1）" in step["error"]
    # 审计 diagnostic 保留具体原因（维护者通道不变）
    rendered = json.dumps(audit_run_failed(env["db"], run["id"]), ensure_ascii=False)
    assert "草稿基于旧版本" in rendered and "受理校验失败" in rendered
    # 固定安全标记名副其实：detail_safe=True → 运行快照 error_safe
    detail = (await client.get(f"/api/runs/{run['id']}")).json()
    assert detail["snapshot"].get("error_safe") is True
    # 正式数据未修改（版本推进后无新写入；在撤权段之前核验业务读取）
    after = (await client.get("/api/business/documents/001")).json()
    assert after["version"] == saved["version"] and after["note"] == saved["note"]
    # 撤权遮蔽保持（现行保守规则不回退）：来源对象撤权后运行详情拒绝访问，
    # 会话读取不含动态版本号等详情内容
    set_doc_sync(env["db"], "001", "restricted")
    denied = await client.get(f"/api/runs/{run['id']}")
    assert denied.status_code == 403
    masked_session = (await client.get(f"/api/sessions/{session}")).json()
    assert "（v1）" not in json.dumps(masked_session, ensure_ascii=False)


async def test_stale_draft_route_feedback(review_model_env):
    """W02（路由路径）：foundation.route 选择候选场景后同一拒绝点——运行级
    与会话反馈含原因与下一步（不只修助手单一入口）；失败即停、无候选、无写入。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    saved = await _bump_doc_version(client, env, "wo013-w02-bump-r")
    await select(model, "review_lab.nl_propose_note")
    session = await new_session(client, "W02-路由旧草稿")
    run = await wait_run(client, await send_route(
        client, session, "wo013-w02-route", "按草稿改备注",
        page=_stale_page()), {"failed"})
    error = run["error"]
    assert "草稿基于旧版本" in error and "核对最新数据" in error
    assert "未形成候选" in error
    assert "v1" not in error and "v2" not in error
    assert run["action"] is None
    failed_step = next(s for s in run["steps"] if s.get("status") == "failed")
    assert "草稿基于旧版本（v1）" in (failed_step.get("error") or "")
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assert "草稿基于旧版本" in visible["messages"][-1]["content"]
    after = (await client.get("/api/business/documents/001")).json()
    assert after["version"] == saved["version"] and after["note"] == saved["note"]


async def test_stale_draft_acceptance_response_keeps_detail(review):
    """W02（回归保护）：直接选择候选场景的受理同步响应保留带版本号的详细
    文案（页面即时定位不变）；非空草稿缺失基准的拒绝文案不变。"""
    session = await new_session(review, "W02-受理回归")
    page = _stale_page()
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "wo013-w02-direct", "scene_id": "review_lab.suggest_note",
        "prompt": "候选", "page": page, "delay_ms": 5})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert "草稿基于旧版本（v1）" in detail and "当前正式版本 v2" in detail
    assert "核对最新数据" in detail
    missing = doc_snapshot()
    del missing["draft_base_version"]
    response2 = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "wo013-w02-missing", "scene_id": "review_lab.suggest_note",
        "prompt": "候选", "page": missing, "delay_ms": 5})
    assert response2.status_code == 422, response2.text
    assert "缺少真实基础版本" in response2.json()["detail"]
