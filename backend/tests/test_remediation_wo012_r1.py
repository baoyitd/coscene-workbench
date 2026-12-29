"""CF-WO-012 R1 整改：错误诊断脱敏、来源撤权遮蔽与工具异常分类——定向检查。

对应独立复验的三个合成反例：

- F01：`classify_model_error` 与相关诊断链路先对**完整**内容脱敏、再限长截断——
  较长的带引号凭据值（闭合引号在截断边界之外）不再以片段进入运行详情、步骤
  diagnostic、会话读取与审计；短值、长值、无敏感内容与跨行引号值分别验证；
  超时/连接/5xx/4xx 分类行为不变。`external._brief` 的同源截断顺序一并加固。
- F02：来源撤权后，运行详情、同会话读取与页面找回中的运行级错误与步骤
  error/diagnostic 同样按既有派生遮蔽处理（保留状态与定位；恢复权限后随读取
  还原）；审计留痕保留供维护者定位，不经业务用户读取接口暴露。
- F03：领域工具意外异常不再误称"模型调用未成功"，也不向业务用户暴露内部
  异常类型——使用准确的工具失败说明；原始摘要脱敏后进入 diagnostic 留痕；
  失败即停、无候选、不隐式重试；标准 Agent（本机替身路径）同样准确分类。

全部使用合成标记与本机协议替身；非真实模型、非真实凭据。
"""

from __future__ import annotations

import json

import psycopg
from conftest import captured_model_requests, new_session, sync_dsn, wait_run
from test_assistant_wo012 import assist_step_of, script, send_assist
from test_page_direct import DOC

ASSIST = "foundation.assist"
CANARY = "SYNTHETIC_CANARY_7G2X"          # F01 凭据样式合成标记
SOURCE_MARK = "SYNTHETIC_SOURCE_ONLY_9E4K"  # F02 来源内容合成标记


def set_doc_sync(db_name: str, doc_id: str, visibility: str, note: str | None = None):
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as db:
        if note is None:
            db.execute("UPDATE review_lab_documents SET visibility=%s WHERE id=%s",
                       (visibility, doc_id))
        else:
            db.execute("UPDATE review_lab_documents SET visibility=%s, note=%s"
                       " WHERE id=%s", (visibility, note, doc_id))


def audit_run_failed(db_name: str, run_id: str) -> dict:
    with psycopg.connect(sync_dsn(db_name)) as conn:
        row = conn.execute(
            "SELECT detail FROM foundation_audit WHERE run_id=%s AND event='run_failed'"
            " ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    assert row is not None, "失败运行必须有 run_failed 审计"
    return row[0]


# ---------------------------------------------------------------- F01 单元层

def test_safe_error_brief_redacts_full_content_before_truncation():
    """F01：先脱敏后截断——闭合引号在 200 字符边界之外的长值被整体识别。"""
    from foundation.safety import TRUNCATION_MARK, safe_error_brief

    secret = (CANARY + " ") * 18  # 约 400+ 字符，闭合引号远超 200 边界
    rendered = safe_error_brief(f'password="{secret}"', 200)
    assert CANARY not in rendered
    assert "已脱敏" in rendered
    # 无敏感长文本：截断有显式标记，内容保留定位价值
    long_plain = "plain synthetic failure detail " + "x" * 500
    rendered = safe_error_brief(long_plain, 200)
    assert rendered.startswith("plain synthetic failure detail")
    assert TRUNCATION_MARK in rendered
    # 跨行引号值：整段脱敏后首行不含任何片段
    multiline = f'password="first {CANARY}\nsecond line" trailing'
    assert CANARY not in safe_error_brief(multiline, 200)
    # 短敏感值与无敏感短文本
    assert CANARY not in safe_error_brief(f'token="{CANARY}"', 200)
    assert safe_error_brief("合成连接被重置", 200) == "合成连接被重置"


def test_classify_model_error_long_secret_not_in_diagnostic():
    """F01（合成反例）：长引号凭据值——detail 与 diagnostic 均无标记，
    diagnostic 保留安全类别与脱敏标识。"""
    from foundation.models import classify_model_error

    secret = (CANARY + " ") * 18
    error = classify_model_error(RuntimeError(f'password="{secret}"'))
    assert CANARY not in error.detail
    assert CANARY not in (error.diagnostic or "")
    assert "已脱敏" in error.diagnostic
    assert "RuntimeError" in error.diagnostic  # 定位信息保留


def test_classify_model_error_categories_unchanged():
    """F01 约束：超时/连接/5xx/4xx/其他分类与用户文案类别不变。"""
    from foundation.models import (ModelProtocolError, ModelUnavailable,
                                   classify_model_error)

    timeout_cls = type("APITimeoutError", (Exception,), {})
    error = classify_model_error(timeout_cls("request timed out"))
    assert isinstance(error, ModelUnavailable) and "超时" in error.detail

    connect_cls = type("APIConnectionError", (Exception,), {})
    error = classify_model_error(connect_cls("connection refused"))
    assert isinstance(error, ModelUnavailable) and "连接失败" in error.detail

    class StatusError(Exception):
        def __init__(self, message: str, status_code: int):
            super().__init__(message)
            self.status_code = status_code

    error = classify_model_error(StatusError("boom", 500))
    assert isinstance(error, ModelUnavailable) and "HTTP 500" in error.detail
    error = classify_model_error(StatusError("bad request", 400))
    assert isinstance(error, ModelProtocolError) and "HTTP 400" in error.detail
    error = classify_model_error(StatusError("odd response", 422))
    assert isinstance(error, ModelProtocolError) and "拒绝" in error.detail

    error = classify_model_error(ValueError("malformed payload"))
    assert isinstance(error, ModelProtocolError) and "模型调用未成功" in error.detail
    # 失败结果说明与不隐式重试语义保留
    for item in (classify_model_error(timeout_cls("t")),
                 classify_model_error(StatusError("boom", 500)),
                 classify_model_error(ValueError("x"))):
        assert "未形成候选" in item.detail and "业务数据未修改" in item.detail


def test_external_brief_redacts_before_truncation():
    """F01 同源加固：远端拒绝详情的 _brief 先脱敏再限长（旧实现先截断）。"""
    from foundation.external import _brief

    class FakeResponse:
        status_code = 409
        text = "rejected because password=\"" + ("SYNTH_EXT_CANARY " * 30) + "\""

        def json(self):
            raise ValueError("no json body")

    rendered = _brief(FakeResponse())
    assert "SYNTH_EXT_CANARY" not in rendered
    assert "已脱敏" in rendered
    # 普通短详情原样保留（既有远端拒绝文案不受影响）
    class PlainResponse:
        status_code = 409
        text = "版本冲突"

        def json(self):
            raise ValueError("no json body")

    assert _brief(PlainResponse()) == "版本冲突"


# ---------------------------------------------------------------- F01 端到端

async def test_provider_500_secret_absent_from_all_exits(review_model_env):
    """F01（合成反例端到端）：替身 500 回显长引号凭据——运行详情、步骤
    diagnostic、会话读取与审计均无合成标记；diagnostic 保留类别与定位。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    secret = (CANARY + " ") * 18
    raw = f'password="{secret}"'
    await script(model, [{"http_error": 500, "body": {"error": {"message": raw}}}])
    session = await new_session(client, "R1-F01")
    run = await wait_run(client, await send_assist(
        client, session, "wo012-r1-f01", "解释当前资料"), {"failed"})
    # 用户可见错误：准确类别，不含凭据片段
    assert "不可用" in run["error"] and "HTTP 500" in run["error"]
    assert CANARY not in run["error"]
    # 运行详情整体（含全部步骤的 error/diagnostic）
    assert CANARY not in json.dumps(run, ensure_ascii=False)
    step = assist_step_of(run)
    assert step["status"] == "failed"
    assert "已脱敏" in step["diagnostic"] and CANARY not in step["diagnostic"]
    assert "500" in step["diagnostic"]  # 安全类别与定位保留
    # 会话读取（运行列表 + 消息）
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assert CANARY not in json.dumps(visible, ensure_ascii=False)
    # 审计留痕：无凭据片段，保留脱敏标识供维护者定位
    rendered = json.dumps(audit_run_failed(env["db"], run["id"]), ensure_ascii=False)
    assert CANARY not in rendered and "已脱敏" in rendered
    assert len(await captured_model_requests(model)) == 1  # 不隐式重试


# ---------------------------------------------------------------- F02 端到端

async def test_source_revocation_masks_error_and_diagnostic(review_model_env):
    """F02（合成反例）：获准读取 002 → 供应商错误回显其内容 → 撤权后，
    运行详情/会话读取/页面找回的错误与 diagnostic 均遮蔽（状态与定位保留）；
    审计留痕保留（维护者通道，不经业务接口暴露）；恢复权限后随读取还原。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    set_doc_sync(env["db"], "002", "normal", note=SOURCE_MARK)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"http_error": 500,
         "body": {"error": {"message": "synthetic provider echo: " + SOURCE_MARK}}},
    ])
    session = await new_session(client, "R1-F02")
    run = await wait_run(client, await send_assist(
        client, session, "wo012-r1-f02", "请读取 002"), {"failed"})
    # 权限仍允许期间：来源内容正常可读（工具输出与 diagnostic）
    assert SOURCE_MARK in json.dumps(run, ensure_ascii=False)
    assert SOURCE_MARK in assist_step_of(run)["diagnostic"]
    # 撤销 002 读取权限
    set_doc_sync(env["db"], "002", "restricted")
    detail = (await client.get(f"/api/runs/{run['id']}")).json()
    assert detail.get("derived_masked") is True
    assert detail["status"] == "failed"  # 运行状态保留
    assert SOURCE_MARK not in json.dumps(detail, ensure_ascii=False), \
        "撤权后运行详情（含错误与 diagnostic）仍含来源内容"
    masked_step = assist_step_of(detail)
    assert "遮蔽" in masked_step.get("diagnostic", "")
    # 运行级错误为宿主固定分类文案（detail_safe：非敏感定位，不回显来源内容）：
    # 保留原样；可能回显来源的错误文本走同一分支遮蔽（见下一测试）
    assert "HTTP 500" in (detail.get("error") or "")
    assert SOURCE_MARK not in (detail.get("error") or "")
    tool_step = next(s for s in detail["steps"] if s.get("tool") == "review_lab.read_document")
    assert tool_step["output"].get("masked") is True  # 既有工具输出遮蔽不回退
    assert tool_step.get("tool") and tool_step.get("status")  # 非敏感定位保留
    # 会话读取（同会话运行 + 消息）不绕过
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assert SOURCE_MARK not in json.dumps(visible, ensure_ascii=False)
    session_run = next(item for item in visible["runs"] if item["id"] == run["id"])
    assert session_run.get("derived_masked") is True
    # 页面找回不绕过
    recovery = await client.get(
        "/api/pages/review_lab.document/runs",
        params={"object_type": "review_lab.document", "object_id": DOC["id"]})
    assert recovery.status_code == 200, recovery.text
    assert SOURCE_MARK not in json.dumps(recovery.json(), ensure_ascii=False)
    # 审计留痕保留（安全运维通道：无业务用户读取接口，供维护者定位）
    assert SOURCE_MARK in json.dumps(
        audit_run_failed(env["db"], run["id"]), ensure_ascii=False)
    # 恢复权限：按既有派生遮蔽语义随读取还原
    set_doc_sync(env["db"], "002", "normal")
    restored = (await client.get(f"/api/runs/{run['id']}")).json()
    assert not restored.get("derived_masked")
    assert SOURCE_MARK in json.dumps(restored, ensure_ascii=False)


async def test_domain_error_echoing_source_masked_in_run_error(review_model_env,
                                                               monkeypatch):
    """F02（旧 run.error 出口，合成基线证实的通道）：领域错误文本回显来源
    内容时，撤权后运行级错误与步骤错误随派生遮蔽（非宿主固定文案不保留）；
    恢复权限后随读取还原。宿主固定分类文案的保留见上一测试。"""
    from foundation.contracts import DomainError

    env = review_model_env
    client, model = env["client"], env["model"]
    set_doc_sync(env["db"], "002", "normal", note=SOURCE_MARK)
    domain = env["app"].state.domain

    async def echoing_compliance(db, actor, payload):
        # 合成：领域错误文本回显了来源内容（旧版 run.error 泄漏形态）
        raise DomainError(f"合规检查无法处理该备注: {payload.get('note')}")

    monkeypatch.setattr(domain, "check_compliance", echoing_compliance)
    await script(model, [
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "002"}}]},
        {"tool_calls": [{"name": "review_lab__check_compliance",
                         "arguments": {"note": SOURCE_MARK}}]},
    ])
    session = await new_session(client, "R1-F02-error")
    run = await wait_run(client, await send_assist(
        client, session, "wo012-r1-f02b", "读取 002 并检查备注"), {"failed"})
    # 权限仍允许期间：错误文本如实可读
    assert SOURCE_MARK in run["error"]
    set_doc_sync(env["db"], "002", "restricted")
    detail = (await client.get(f"/api/runs/{run['id']}")).json()
    assert detail.get("derived_masked") is True
    assert detail["status"] == "failed"
    assert SOURCE_MARK not in json.dumps(detail, ensure_ascii=False), \
        "撤权后运行详情（错误/步骤 error/diagnostic）仍含来源内容"
    assert "遮蔽" in detail["error"]  # 非安全错误文本的运行级出口被遮蔽
    # 会话读取与页面找回不绕过
    visible = (await client.get(f"/api/sessions/{session}")).json()
    assert SOURCE_MARK not in json.dumps(visible, ensure_ascii=False)
    recovery = await client.get(
        "/api/pages/review_lab.document/runs",
        params={"object_type": "review_lab.document", "object_id": DOC["id"]})
    assert recovery.status_code == 200, recovery.text
    assert SOURCE_MARK not in json.dumps(recovery.json(), ensure_ascii=False)
    # 恢复权限后随读取还原
    set_doc_sync(env["db"], "002", "normal")
    restored = (await client.get(f"/api/runs/{run['id']}")).json()
    assert SOURCE_MARK in restored["error"]


# ---------------------------------------------------------------- F03 端到端

async def test_domain_tool_exception_not_model_failure(review_model_env, monkeypatch):
    """F03（合成反例）：领域只读工具意外异常——不再误称模型调用失败，
    不暴露内部异常类型；失败即停、无候选、不隐式重试；diagnostic 留痕保留
    原始类型供维护者定位。"""
    env = review_model_env
    client, model = env["client"], env["model"]
    domain = env["app"].state.domain

    async def failing_document_tool(db, actor, payload):
        raise RuntimeError("synthetic domain tool fault")

    monkeypatch.setattr(domain, "read_document", failing_document_tool)
    await script(model, [{"tool_calls": [{
        "name": "review_lab__read_document", "arguments": {"id": "001"}}]}])
    session = await new_session(client, "R1-F03")
    run = await wait_run(client, await send_assist(
        client, session, "wo012-r1-f03", "解释当前资料"), {"failed"})
    error = run["error"]
    assert "模型调用未成功" not in error and "模型服务" not in error
    assert "RuntimeError" not in error  # 不向业务用户暴露内部异常类型
    assert "意外错误" in error and "review_lab.read_document" in error
    assert "未形成候选" in error and "业务数据未修改" in error and "未隐式重试" in error
    assert run["action"] is None and run["status"] == "failed"
    # 工具步骤如实留痕失败；助手步骤 diagnostic 保留原始类型（维护者定位）
    tool_step = next(s for s in run["steps"] if s.get("tool") == "review_lab.read_document")
    assert tool_step["status"] == "failed"
    assert "synthetic domain tool fault" in tool_step["error"]
    step = assist_step_of(run)
    assert "RuntimeError" in step["diagnostic"]
    assert "synthetic domain tool fault" in step["diagnostic"]
    # 恰好一次模型请求（工具失败即停，不隐式重试、不再回模型）
    assert len(await captured_model_requests(model)) == 1
    # 失败对业务用户可见（会话消息），使用同一准确说明
    last = (await client.get(f"/api/sessions/{session}")).json()["messages"][-1]
    assert "处理失败" in last["content"] and "意外错误" in last["content"]
    assert "RuntimeError" not in last["content"]
    # 审计：分类准确（非模型失败），diagnostic 保留原始类型
    rendered = json.dumps(audit_run_failed(env["db"], run["id"]), ensure_ascii=False)
    assert "模型调用未成功" not in rendered
    assert "RuntimeError" in rendered and "意外错误" in rendered


async def test_synthetic_agent_tool_exception_classification(pair, monkeypatch):
    """F03：标准 Agent（本机确定性替身路径）的工具意外异常同样准确分类——
    失败即停、无候选、业务不变；不误称模型失败、不暴露异常类型。"""
    from conftest import login
    from test_standard_agent import chat_agent

    alice = pair["clients"][0]
    await login(alice, "alice")
    domain = pair["apps"][0].state.domain

    async def failing_document_tool(db, actor, payload):
        raise RuntimeError("synthetic agent tool fault")

    monkeypatch.setattr(domain, "read_document", failing_document_tool)
    session = await new_session(alice, "R1-F03 标准 Agent")
    run_id = await chat_agent(alice, session, "wo012-r1-f03-agent",
                              "review_lab.review_note_agent", "合成任务",
                              "review_lab.document", DOC, {"note": "第一份草稿"})
    run = await wait_run(alice, run_id, {"failed"})
    assert "意外错误" in run["error"] and "RuntimeError" not in run["error"]
    assert "模型调用未成功" not in run["error"]
    assert run["action"] is None and run["continuation"] is None
    agent_step = next(s for s in run["steps"] if s.get("agent") == "review_lab.reviewer")
    assert agent_step["status"] == "failed"
    assert "RuntimeError" in agent_step["diagnostic"]
    tool_step = next(s for s in run["steps"] if s.get("tool") == "review_lab.read_document")
    assert tool_step["status"] == "failed"
    assert "synthetic agent tool fault" in tool_step["error"]
    # 业务数据不变（失败即停，无写入）
    assert (await alice.get("/api/business/documents/001")).json()["version"] == "1"
