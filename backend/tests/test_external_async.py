"""CF-WO-005 W01：可查询异步外部任务的本机合成闭环。

覆盖：异步编号持久化；刷新只查原任务不重复提交；完成后经领域结果处理器
映射为本地候选（确认前事实不变），确认后按领域规则保存；明确失败；远端
查询暂时失败不丢编号；受理后对象变化时旧候选到期不覆盖新事实。
"""

from __future__ import annotations

import httpx
import pytest

from conftest import doc_snapshot, wait_run

pytestmark = pytest.mark.asyncio


async def start_async_review(client, request_id: str, note: str = "需要复核",
                             version: str = "1", session: str | None = None):
    body = {
        "request_id": request_id, "scene_id": "review_lab.remote_review_task",
        "page": doc_snapshot("001", version, note), "delay_ms": 5}
    if session is not None:
        body["prompt"] = "外部复核"
        response = await client.post(f"/api/sessions/{session}/turns", json=body)
    else:
        response = await client.post("/api/runs", json=body)
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def refresh(client, run_id: str) -> dict:
    response = await client.post(f"/api/runs/{run_id}/external-refresh")
    assert response.status_code == 200, response.text
    return response.json()


async def stats(env) -> dict:
    return (await env["standin"]["client"].get("/test/stats")).json()


async def test_async_task_full_lifecycle_with_confirmation(review_env):
    client = review_env["client"]
    run_id = await start_async_review(client, "ext-async-1")
    run = await wait_run(client, run_id, {"waiting_external"})
    call = run["external_calls"][0]
    assert call["status"] == "accepted" and call["task_id"], "任务编号可靠保存"
    task_id = call["task_id"]

    # 处理中刷新：只查原任务，不重复提交；本地候选尚未形成
    result = await refresh(client, run_id)
    assert any("仍在处理中" in note for note in result["refresh"])
    assert (await stats(review_env))["posts"]["/tasks"] == 1
    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert run["status"] == "waiting_external" and run["action"] is None

    # 远端完成任务后刷新：经领域结果处理器映射为候选——确认前业务事实不变
    done = await review_env["standin"]["client"].post(f"/test/tasks/{task_id}/complete")
    assert done.status_code == 200
    result = await refresh(client, run_id)
    assert any("已完成" in note for note in result["refresh"])
    run = result["run"]
    assert run["status"] == "waiting_action"
    action = run["action"]
    assert action["status"] == "pending"
    assert action["payload"]["note"] == "[外部复核] 需要复核"
    assert action["target"]["version"] == "1"
    doc = (await client.get("/api/business/documents/001")).json()
    assert doc["version"] == "1" and doc["note"] == "原始备注", "确认前事实不变"

    # 人确认后按领域规则保存（与本地候选同一公共动作/受控事务）
    decided = await client.post(f"/api/actions/{action['id']}/decision",
                                json={"decision": "confirm"})
    assert decided.status_code == 200 and decided.json()["status"] == "committed"
    final = await wait_run(client, run_id, {"succeeded"})
    doc = (await client.get("/api/business/documents/001")).json()
    assert doc["note"] == "[外部复核] 需要复核" and doc["version"] == "2"

    # 再次刷新与重复确认：不重复远端提交、不重复业务效果
    idle = await refresh(client, run_id)
    assert any("无处理中的外部调用" in note or "无需" in note for note in idle["refresh"])
    replay = await client.post(f"/api/actions/{action['id']}/decision",
                               json={"decision": "confirm"})
    assert replay.json()["replayed"] is True
    assert (await stats(review_env))["posts"]["/tasks"] == 1
    assert (await client.get("/api/business/documents/001")).json()["version"] == "2"


async def test_async_task_explicit_failure(review_env):
    client = review_env["client"]
    run_id = await start_async_review(client, "ext-async-fail-1")
    run = await wait_run(client, run_id, {"waiting_external"})
    task_id = run["external_calls"][0]["task_id"]
    await review_env["standin"]["client"].post(f"/test/tasks/{task_id}/fail")
    result = await refresh(client, run_id)
    assert any("明确失败" in note for note in result["refresh"])
    assert result["run"]["status"] == "failed"
    assert result["run"]["external_calls"][0]["status"] == "failed"
    assert "明确失败" in (result["run"]["error"] or "")


async def test_async_query_outage_keeps_task_id_without_resubmit(review_env):
    client, standin = review_env["client"], review_env["standin"]
    run_id = await start_async_review(client, "ext-async-outage-1")
    run = await wait_run(client, run_id, {"waiting_external"})
    task_id = run["external_calls"][0]["task_id"]

    await standin["client"].post("/test/query-block", params={"enabled": "true"})
    result = await refresh(client, run_id)
    assert any("暂时失败" in note for note in result["refresh"])
    call = result["run"]["external_calls"][0]
    assert call["task_id"] == task_id and call["status"] == "accepted", \
        "查询暂失败不丢编号、不改变受理状态"
    counters = await stats(review_env)
    assert counters["posts"]["/tasks"] == 1, "查询失败不重新提交任务"

    await standin["client"].post("/test/query-block", params={"enabled": "false"})
    await standin["client"].post(f"/test/tasks/{task_id}/complete")
    result = await refresh(client, run_id)
    assert result["run"]["status"] == "waiting_action"

    # 已保存候选 / 完成后会话可正常删除（已结束事项不受保护）
    decided = await client.post(f"/api/actions/{result['run']['action']['id']}/decision",
                                json={"decision": "reject"})
    assert decided.status_code == 200


async def test_async_result_stale_target_does_not_overwrite(review_env):
    """受理后对象已变化：按受理版本映射的候选在确认时到期拒绝，不覆盖新事实。"""
    client = review_env["client"]
    run_id = await start_async_review(client, "ext-async-stale-1")
    run = await wait_run(client, run_id, {"waiting_external"})
    task_id = run["external_calls"][0]["task_id"]
    # 对象在等待期间被其他路径更新（普通页面直存）
    saved = await client.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "1", "note": "人工已更新"})
    assert saved.status_code == 200
    await review_env["standin"]["client"].post(f"/test/tasks/{task_id}/complete")
    result = await refresh(client, run_id)
    run = result["run"]
    assert run["status"] == "waiting_action"
    decided = await client.post(f"/api/actions/{run['action']['id']}/decision",
                                json={"decision": "confirm"})
    assert decided.status_code == 409, "确认到期目标明确拒绝"
    doc = (await client.get("/api/business/documents/001")).json()
    assert doc["note"] == "人工已更新" and doc["version"] == "2", "不覆盖新事实"
    assert (await stats(review_env))["posts"]["/tasks"] == 1


async def test_async_uncertain_then_remote_confirms_never_received(review_env):
    """提交在途断连（待核对，不假设未发生）；随后远端按原请求明确查无→
    确知未发生：记录明确失败并可按文档人工核对，不自动重提。"""
    import asyncio
    client, standin = review_env["client"], review_env["standin"]
    port = int(standin["base"].rsplit(":", 1)[1])
    run_id = await start_async_review(client, "ext-async-uncertain-1")
    run = await wait_run(client, run_id, {"waiting_external"})
    task_id = run["external_calls"][0]["task_id"]
    assert (await stats(review_env))["posts"]["/tasks"] == 1

    # 发起第二次提交前关闭替身（提交必然无法到达）→ 待核对，不假设失败
    standin["process"].kill(); standin["process"].wait()
    run2 = await start_async_review(client, "ext-async-uncertain-2", note="复核第二段")
    run2_view = await wait_run(client, run2, {"needs_review"}, timeout=30)
    call2 = run2_view["external_calls"][0]
    assert call2["status"] == "needs_review" and call2["task_id"] is None

    # 同端口新替身（独立存储，之前请求当然不存在）：按原请求查询→明确未受理
    from conftest import launch_standin
    import subprocess
    process, base = await asyncio.to_thread(launch_standin, port)
    try:
        result = await refresh(client, run2)
        assert any("未受理" in note for note in result["refresh"])
        run2_after = result["run"]
        call2_after = run2_after["external_calls"][0]
        assert call2_after["status"] == "failed", "确知未发生：不显示为成功或仍在处理"
        assert "未受理" in (call2_after["error"] or "")
        fresh = httpx.AsyncClient(base_url=base, timeout=30)
        counters = (await fresh.get("/test/stats")).json()
        assert counters["posts"]["/tasks"] == 0, "重查只是查询，不重复提交任务"
        await fresh.aclose()
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill(); process.wait(timeout=10)

    # 原第一个任务编号不受影响
    run1_after = (await client.get(f"/api/runs/{run_id}")).json()
    assert run1_after["external_calls"][0]["task_id"] == task_id
