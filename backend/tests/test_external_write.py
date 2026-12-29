"""CF-WO-005 W02：AI 提出的远端正式变更先经公共人工确认。

覆盖：确认前远端提交次数为零且远端合成事实不变；拒绝不发送；确认后发送
一次且只一次、远端事实按领域核验改变；重复确认/刷新不重发；本地目标过期
与远端前提失败都不覆盖新事实；动作不把"仅批准/远端受理"显示为已保存。
"""

from __future__ import annotations

import pytest

from conftest import doc_snapshot, new_session, wait_run

pytestmark = pytest.mark.asyncio


async def propose_publish(client, request_id: str, note: str = "正式发布V1",
                          version: str | None = None, session: str | None = None,
                          doc_id: str = "001"):
    if version is None:
        version = (await client.get(f"/api/business/documents/{doc_id}")).json()["version"]
    body = {
        "request_id": request_id, "scene_id": "review_lab.propose_publish",
        "page": doc_snapshot(doc_id, version, note), "delay_ms": 5}
    if session is not None:
        body["prompt"] = "发布到外部交换"
        response = await client.post(f"/api/sessions/{session}/turns", json=body)
    else:
        response = await client.post("/api/runs", json=body)
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"waiting_action"})
    assert run["action"]["payload"]["note"] == note
    assert run["action"]["target"]["version"] == version
    return run


async def stats(env) -> dict:
    return (await env["standin"]["client"].get("/test/stats")).json()


async def remote_entry(env, doc_id: str = "001"):
    response = await env["standin"]["client"].get(f"/exchange/entries/{doc_id}")
    return response.json() if response.status_code == 200 else None


async def decide(client, action_id: str,
                 decision: str = "confirm", expect: int | None = 200) -> dict:
    response = await client.post(f"/api/actions/{action_id}/decision",
                                 json={"decision": decision})
    if expect is not None:
        assert response.status_code == expect, response.text
    return response.json() if response.status_code == 200 else response


async def test_zero_submit_before_confirmation_and_reject_sends_nothing(review_env):
    client = review_env["client"]
    run = await propose_publish(client, "ext-w-zero-1")
    action = run["action"]
    action_view = (await client.get(f"/api/actions/{action['id']}")).json()
    assert action_view["status"] == "pending"
    assert action_view["payload"]["note"] == "正式发布V1"
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 0, \
        "确认前远端提交次数为零"
    assert await remote_entry(review_env) is None, "确认前远端合成事实不变"

    decided = await decide(client, action["id"], "reject")
    assert decided["status"] == "rejected"
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 0, "拒绝不发送"
    assert await remote_entry(review_env) is None
    run_after = (await client.get(f"/api/runs/{run['id']}")).json()
    assert run_after["status"] == "rejected"


async def test_confirm_sends_once_and_returns_verified_receipt(review_env):
    client = review_env["client"]
    run = await propose_publish(client, "ext-w-once-1")
    action = run["action"]

    decided = await decide(client, action["id"], "confirm")
    assert decided["status"] == "external_pending", \
        "批准不等于本地已保存或远端已完成"
    assert decided["receipt"]["note"].startswith("已批准")
    assert (await stats(review_env))["posts"]["/exchange/publish"] <= 1

    final = await wait_run(client, run["id"], {"succeeded"})
    assert final["action"]["status"] == "external_succeeded"
    assert "远端回执" in final["result"]["display"]
    entry = await remote_entry(review_env)
    assert entry and entry["note"] == "正式发布V1" and entry["published_version"] == 1
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 1, "只发送一次"

    # 本地业务表不受远端变更影响（远端效果不进入本地同库事务）
    doc = (await client.get("/api/business/documents/001")).json()
    assert doc["note"] == "原始备注" and doc["version"] == "1"

    # 重复确认：回放既有批准与结果，不产生第二次提交
    replay = await decide(client, action["id"], "confirm")
    assert replay["replayed"] is True and replay["status"] == "external_succeeded"
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 1
    entry_after = await remote_entry(review_env)
    assert entry_after["receipt_id"] == entry["receipt_id"], "不产生第二次远端效果"

    # 相反决定冲突；刷新状态不再发送
    opposite = await decide(client, action["id"], "reject", expect=409)
    refreshed = await client.post(f"/api/runs/{run['id']}/external-refresh")
    assert refreshed.status_code == 200
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 1


async def test_stale_local_target_blocks_send(review_env):
    client = review_env["client"]
    run = await propose_publish(client, "ext-w-stale-1", version="1")
    # 确认前目标已被其它路径更新
    saved = await client.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "1", "note": "人工先更新"})
    assert saved.status_code == 200
    conflict = await decide(client, run["action"]["id"], "confirm", expect=409)
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 0, "过期不发送"
    assert await remote_entry(review_env) is None
    assert (await client.get("/api/business/documents/001")).json()["note"] == "人工先更新"


async def test_remote_precondition_failure_does_not_overwrite(review_env):
    client, standin = review_env["client"], review_env["standin"]
    run = await propose_publish(client, "ext-w-cond-1")
    # 远端先有了更新的事实（模拟外部并发写入更新的发布版本）
    import hashlib
    import json as _json
    payload = {"object": {"type": "review_lab.document", "id": "001", "version": "7"},
               "note": "外部已发布的新事实"}
    digest = hashlib.sha256(_json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":")).encode()).hexdigest()
    newer = await standin["client"].post("/exchange/publish", json={
        "request_id": "external-party-1", "payload_hash": digest, "payload": payload})
    assert newer.status_code == 200

    decided = await decide(client, run["action"]["id"], "confirm")
    assert decided["status"] == "external_pending"
    final = await wait_run(client, run["id"], {"failed"})
    assert final["action"]["status"] == "external_failed"
    assert "明确失败" in (final["error"] or "") or "拒绝" in (final["error"] or "")
    entry = await remote_entry(review_env)
    assert entry["note"] == "外部已发布的新事实", "远端条件失败不覆盖更新的合成事实"
    assert entry["published_version"] == 7
    # 实际 POST 总数 = 外部并发方 1 次 + 本系统认定的发送恰好 1 次（被拒、不重复）
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 2


async def test_client_cannot_send_extra_fields_to_decision(review_env):
    client = review_env["client"]
    run = await propose_publish(client, "ext-w-strict-1")
    response = await client.post(f"/api/actions/{run['action']['id']}/decision", json={
        "decision": "confirm", "payload": {"note": "篡改"},
        "target": {"type": "review_lab.document", "id": "001", "version": "1"},
        "task_id": "forged-task-id"})
    assert response.status_code == 422, "决定体只接受 decision 字段；候选与编号不可替换"
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 0


async def test_publish_via_chat_and_session_protection(review_env):
    client = review_env["client"]
    session = await new_session(client, "发布会话")
    run = await propose_publish(client, "ext-w-chat-1", session=session)
    deletion_before = await client.delete(f"/api/sessions/{session}")
    assert deletion_before.status_code == 409 and "待确认动作" in deletion_before.json()["detail"]
    decided = await decide(client, run["action"]["id"], "confirm")
    assert decided["status"] == "external_pending"
    final = await wait_run(client, run["id"], {"succeeded"})
    view = (await client.get(f"/api/sessions/{session}")).json()
    assert any("已批准远端变更" in m["content"] for m in view["messages"])
    assert any("外部交换发布完成" in m["content"] for m in view["messages"])
    deletion_after = await client.delete(f"/api/sessions/{session}")
    assert deletion_after.status_code == 200, "已结束的远端事项不阻止删除"
