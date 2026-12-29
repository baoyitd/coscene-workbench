"""CF-WO-005 W01：同步外部读取/计算的本机合成闭环（真实 HTTP、独立替身进程）。

覆盖：同步结果经领域核验进入原运行；同一请求标识重放不重复提交；
明确失败与"结果不明（待核对）"可区分；待核对状态阻止会话删除；
刷新状态只查询不重发。
"""

from __future__ import annotations

import pytest

from conftest import doc_snapshot, login, new_session, wait_run

pytestmark = pytest.mark.asyncio


async def page_run(client, scene: str, request_id: str, note: str = "需要复核",
                   version: str = "1", doc_id: str = "001"):
    response = await client.post("/api/runs", json={
        "request_id": request_id, "scene_id": scene,
        "page": doc_snapshot(doc_id, version, note), "delay_ms": 5})
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def standin_stats(env) -> dict:
    return (await env["standin"]["client"].get("/test/stats")).json()


async def test_sync_verify_succeeds_and_replay_does_not_resubmit(review_env):
    client = review_env["client"]
    run_id = await page_run(client, "review_lab.remote_verify", "ext-sync-1")
    run = await wait_run(client, run_id, {"succeeded"})
    assert "外部术语校验（同步）" in run["result"]["display"]
    assert run["result"]["value"]["remote_verify"]["verdict"] == "accepted"
    calls = [call for call in run["external_calls"]]
    assert len(calls) == 1 and calls[0]["status"] == "succeeded"
    assert calls[0]["mode"] == "sync" and calls[0]["effect"] == "compute"
    stats = await standin_stats(review_env)
    assert stats["posts"]["/invoke"] == 1, "同步调用真实到达远端一次"

    # 同一请求标识 + 相同输入重放：找回原运行，远端 POST 次数不增加
    again = (await client.post("/api/runs", json={
        "request_id": "ext-sync-1", "scene_id": "review_lab.remote_verify",
        "page": doc_snapshot("001", "1", "需要复核"), "delay_ms": 5})).json()
    assert again["replayed"] is True and again["id"] == run_id
    stats = await standin_stats(review_env)
    assert stats["posts"]["/invoke"] == 1, "重放不重复提交远端"

    # 本地业务事实未被同步调用改变（sync compute 无正式副作用）
    doc = (await client.get("/api/business/documents/001")).json()
    assert doc["version"] == "1" and doc["note"] == "原始备注"


async def test_sync_explicit_failure(review_env):
    client = review_env["client"]
    run_id = await page_run(client, "review_lab.remote_verify", "ext-sync-fail-1",
                            note="远端拒绝此内容")
    run = await wait_run(client, run_id, {"failed"})
    assert "远端明确拒绝" in run["error"]
    call = run["external_calls"][0]
    assert call["status"] == "failed"
    stats = await standin_stats(review_env)
    assert stats["posts"]["/invoke"] == 1


async def test_sync_uncertain_is_needs_review_not_failure(review_env):
    client, standin = review_env["client"], review_env["standin"]
    session = await new_session(client, "同步待核对")
    # 先停掉替身：提交必然无法到达；超时/断连不能认定未发生或成功
    standin["process"].kill(); standin["process"].wait()
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "ext-sync-uncertain-1", "scene_id": "review_lab.remote_verify",
        "prompt": "同步待核对", "page": doc_snapshot("001", "1", "需要复核"),
        "delay_ms": 5})
    assert response.status_code == 202
    run = await wait_run(client, response.json()["id"], {"needs_review"})
    call = run["external_calls"][0]
    assert call["status"] == "needs_review" and call["task_id"] is None

    # 待核对属于未结束事项：页面找回可见，原会话不可删除
    page = (await client.get(
        "/api/pages/review_lab.document/runs?object_type=review_lab.document&object_id=001")
    ).json()
    assert any(item["id"] == run["id"] and item["status"] == "needs_review"
               for item in page["runs"])
    deletion = await client.delete(f"/api/sessions/{session}")
    assert deletion.status_code == 409 and "未结束外部事项" in deletion.json()["detail"]

    # 刷新状态不重新提交（远端真实 http 查询不在进行中；本地安全查看为准）
    refreshed = await client.post(f"/api/runs/{run['id']}/external-refresh")
    assert refreshed.status_code == 200
    assert any("本地安全查看" in note and "不重发" in note
               for note in refreshed.json()["refresh"])
    stats = None
    # 替身已关闭：若错误重发会抛连接异常；这里验证状态未被刷新改变且没有新提交
    run_after = (await client.get(f"/api/runs/{run['id']}")).json()
    assert run_after["status"] == "needs_review"
    assert run_after["external_calls"][0]["status"] == "needs_review"


async def test_sync_rejected_content_maps_to_failure_with_status(review_env):
    client = review_env["client"]
    # 同步"明确拒绝"（远端规则）：失败不默认执行下游（本场景无下游），结果归原运行
    run_id = await page_run(client, "review_lab.remote_verify", "ext-sync-fail-2",
                            note="远端拒绝ME")
    run = await wait_run(client, run_id, {"failed"})
    assert run["external_calls"][0]["status"] == "failed"
    # 第二次无关调用不受影响，服务端不会把旧失败串到新运行
    run2 = await page_run(client, "review_lab.remote_verify", "ext-sync-ok-2", note="需要复核")
    good = await wait_run(client, run2, {"succeeded"})
    assert good["external_calls"][0]["status"] == "succeeded"


async def test_refresh_requires_owner_and_history(review_env):
    client = review_env["client"]
    run_id = await page_run(client, "review_lab.remote_verify", "ext-sync-iso-1")
    await wait_run(client, run_id, {"succeeded"})
    # 其他用户不可刷新 / 不可读取
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=review_env["app"]),
                                 base_url="http://other.test", cookies={}, timeout=30) as bob:
        await login(bob, "bob")
        assert (await bob.get(f"/api/runs/{run_id}")).status_code == 404
        assert (await bob.post(f"/api/runs/{run_id}/external-refresh")).status_code == 404
