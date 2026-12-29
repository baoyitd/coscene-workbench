"""CF-WO-003 W01：本人会话改名/删除与在途/待确认事项保护。

覆盖（最低自测 1、2）：
- 改名后切换、刷新/重登与进程重启（同库重建应用）一致；空名/超长明确拒绝；
- 删除当前、非当前及最后一个会话后的可用行为；已删除会话不再出现在本人列表，
  也不能继续作为新 Chat 请求/读取/改名/删除的目标；
- 在途请求（accepted/running）与待确认动作（waiting_action）阻止删除并明确提示；
  处理完成后可正常删除；确定性控制的发起/删除交错下不产生孤儿；
- 删除只影响对话容器：已确认的正式业务事实仍可从领域服务读取；页面直接运行
  及其待确认事项不因删除无关会话而丢失；
- 他人（同实例另一用户）与另一实例的会话不能被改名、删除或读取（404）。
"""

from __future__ import annotations

import asyncio

from conftest import (INSTANCES, USERS, client_for, dsn, login, new_session,
                      sync_dsn, wait_run)
from test_page_direct import DOC, activity, propose_note


async def chat(client, session, request_id, scene="review_lab.read_document",
               prompt="读", page_id="review_lab.list", object_ref=DOC, draft=None,
               delay_ms=10, hold=False):
    page = {"page_id": page_id, "object": object_ref, "draft": draft or {}}
    if draft and object_ref:
        page["draft_base_version"] = object_ref["version"]
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": scene, "prompt": prompt,
        "page": page, "delay_ms": delay_ms, "hold_result": hold})
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def titles_by_id(client) -> dict:
    return {item["id"]: item["title"]
            for item in (await client.get("/api/sessions")).json()}


async def rename(client, session, title):
    return await client.patch(f"/api/sessions/{session}", json={"title": title})


async def delete(client, session):
    return await client.delete(f"/api/sessions/{session}")


# --------------------------------------------------------------- 改名

async def test_rename_persists_across_switch_relogin_restart(pair):
    """两个会话：改名后切换、重新登录、进程重启（同库重建应用）显示一致。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    s1 = await new_session(alice, "原名一")
    s2 = await new_session(alice, "原名二")
    response = await rename(alice, s1, "S03 改名后的会话")
    assert response.status_code == 200, response.text
    assert response.json() == {"id": s1, "title": "S03 改名后的会话"}
    # 列表与读取一致；切换会话不影响改名结果
    assert await titles_by_id(alice) == {s1: "S03 改名后的会话", s2: "原名二"}
    view = (await alice.get(f"/api/sessions/{s2}")).json()
    assert view["title"] == "原名二"
    # 重新登录（新客户端、同一数据库）后显示一致
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as relogged:
        await login(relogged, "alice")
        assert await titles_by_id(relogged) == {s1: "S03 改名后的会话", s2: "原名二"}
    # 进程重启等价：同一临时库重建应用后标题持久
    from foundation.instance import create_instance_app
    instance, root = INSTANCES[0]
    restarted = create_instance_app(instance, root, dsn(pair["names"][0]),
                                    synthetic_users=USERS)
    async with restarted.router.lifespan_context(restarted):
        async with await client_for(restarted) as fresh:
            await login(fresh, "alice")
            assert await titles_by_id(fresh) == {s1: "S03 改名后的会话", s2: "原名二"}


async def test_rename_invalid_input_rejected(review):
    """空名称/纯空白/超长/额外字段：明确 422 反馈，原标题不变。"""
    session = await new_session(review, "原标题")
    for bad in ("", "   "):
        response = await rename(review, session, bad)
        assert response.status_code == 422, (bad, response.text)
    too_long = await rename(review, session, "x" * 81)
    assert too_long.status_code == 422
    extra = await review.patch(f"/api/sessions/{session}",
                               json={"title": "带额外字段", "owner": "bob"})
    assert extra.status_code == 422
    missing = await review.patch(f"/api/sessions/{session}", json={})
    assert missing.status_code == 422
    assert await titles_by_id(review) == {session: "原标题"}
    # 首尾空白去除后保存（非空部分有效）
    trimmed = await rename(review, session, "  有效名称  ")
    assert trimmed.status_code == 200 and trimmed.json()["title"] == "有效名称"


async def test_rename_delete_other_user_and_instance_denied(pair):
    """他人与另一实例的会话不能改名、删除或读取（404，不泄露存在性）。"""
    alice, pricing = pair["clients"][0], pair["clients"][1]
    await login(alice, "alice")
    await login(pricing, "alice")
    session = await new_session(alice, "alice 的会话")
    # 同实例另一用户
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as bob:
        await login(bob, "bob")
        assert (await rename(bob, session, "抢来的名字")).status_code == 404
        assert (await delete(bob, session)).status_code == 404
        assert (await bob.get(f"/api/sessions/{session}")).status_code == 404
        assert "alice 的会话" not in (await titles_by_id(bob)).values()
    # 另一实例（独立数据库）：同 ID 不存在
    assert (await rename(pricing, session, "跨实例改名")).status_code == 404
    assert (await delete(pricing, session)).status_code == 404
    assert (await pricing.get(f"/api/sessions/{session}")).status_code == 404
    # 原会话完好
    assert await titles_by_id(alice) == {session: "alice 的会话"}


# --------------------------------------------------------------- 删除

async def test_delete_non_current_keeps_current_work(review):
    """删除非当前会话：目标从列表消失，当前会话消息与工作不受影响。"""
    keep = await new_session(review, "保留会话")
    drop = await new_session(review, "待删会话")
    run_id = await chat(review, keep, "sm-keep-1", prompt="保留会话的请求")
    await wait_run(review, run_id, {"succeeded"})
    assert (await delete(review, drop)).status_code == 200
    assert await titles_by_id(review) == {keep: "保留会话"}
    view = (await review.get(f"/api/sessions/{keep}")).json()
    assert any(m["content"] == "保留会话的请求" for m in view["messages"])
    # 已删除会话：读取/改名/删除/新请求全部 404
    assert (await review.get(f"/api/sessions/{drop}")).status_code == 404
    assert (await rename(review, drop, "复活")).status_code == 404
    assert (await delete(review, drop)).status_code == 404
    denied = await review.post(f"/api/sessions/{drop}/turns", json={
        "request_id": "sm-deleted-target", "scene_id": "review_lab.read_document",
        "prompt": "x", "page": {"page_id": "review_lab.list", "object": DOC,
                                "draft": {}}, "delay_ms": 10})
    assert denied.status_code == 404, "已删除会话不能继续作为新 Chat 请求的目标"


async def test_delete_current_and_last_session_usable(review):
    """删除当前会话后可继续新建并使用；删除最后一个会话后列表为空仍可新建。"""
    s1 = await new_session(review, "一会话")
    s2 = await new_session(review, "二会话")
    # 删除当前选中的 s2
    assert (await delete(review, s2)).status_code == 200
    assert await titles_by_id(review) == {s1: "一会话"}
    run_id = await chat(review, s1, "sm-after-delete", prompt="删除后继续工作")
    await wait_run(review, run_id, {"succeeded"})
    # 删除最后一个会话
    assert (await delete(review, s1)).status_code == 200
    assert (await review.get("/api/sessions")).json() == []
    # 仍可新建并正常工作（界面不卡在已删除会话由浏览器步骤13验证）
    s3 = await new_session(review, "新开始")
    run_id = await chat(review, s3, "sm-fresh", prompt="新会话请求")
    run = await wait_run(review, run_id, {"succeeded"})
    assert run["conversation_id"] == s3


async def test_delete_blocked_by_inflight_then_allowed(review):
    """在途请求（hold 屏障确定性控制）阻止删除并明确提示；完成后可删除。"""
    session = await new_session(review, "在途保护")
    run_id = await chat(review, session, "sm-inflight", prompt="挂起请求", hold=True)
    await asyncio.sleep(0.2)  # 确保运行已被受理（hold 在结果写库前等待）
    blocked = await delete(review, session)
    assert blocked.status_code == 409, blocked.text
    assert "在途请求" in blocked.json()["detail"]
    # 释放后运行完成（只读场景 → succeeded），可正常删除
    await review.post(f"/api/test/runs/{run_id}/release")
    await wait_run(review, run_id, {"succeeded"})
    assert (await delete(review, session)).status_code == 200


async def test_delete_blocked_by_pending_action_until_decided(pair):
    """待确认候选阻止删除；确认或不采用后可删除；已确认业务事实仍可读。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, "候选保护")
    response = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "sm-pending", "scene_id": "review_lab.suggest_note",
        "prompt": "形成候选", "page": {"page_id": "review_lab.document",
                                      "object": DOC, "draft": {"note": "删除保护草稿"},
                                      "draft_base_version": "1"}, "delay_ms": 10})
    run = await wait_run(alice, response.json()["id"], {"waiting_action"})
    blocked = await delete(alice, session)
    assert blocked.status_code == 409 and "待确认动作" in blocked.json()["detail"]
    # 确认候选 → 运行 succeeded → 可删除；业务事实保留且可从领域服务读取
    decided = await alice.post(f"/api/actions/{run['action']['id']}/decision",
                               json={"decision": "confirm"})
    assert decided.status_code == 200 and decided.json()["status"] == "committed"
    assert (await delete(alice, session)).status_code == 200
    saved = (await alice.get("/api/business/documents/001")).json()
    assert saved["note"] == "[审阅建议] 删除保护草稿" and saved["version"] == "2", \
        "删除会话不得删除已形成的正式业务事实"
    # 拒绝路径同样解锁删除
    session2 = await new_session(alice, "拒绝后删除")
    response2 = await alice.post(f"/api/sessions/{session2}/turns", json={
        "request_id": "sm-reject", "scene_id": "review_lab.suggest_note",
        "prompt": "再形成候选", "page": {"page_id": "review_lab.document",
                                       "object": {**DOC, "version": "2"},
                                       "draft": {"note": "拒绝路径"},
                                       "draft_base_version": "2"}, "delay_ms": 10})
    run2 = await wait_run(alice, response2.json()["id"], {"waiting_action"})
    assert (await delete(alice, session2)).status_code == 409
    await alice.post(f"/api/actions/{run2['action']['id']}/decision",
                     json={"decision": "reject"})
    assert (await delete(alice, session2)).status_code == 200
    assert (await alice.get("/api/business/documents/001")).json()["note"] == \
        "[审阅建议] 删除保护草稿", "拒绝不改变正式数据；先前确认的事实保留"


async def test_delete_and_new_run_interleave_no_orphan(pair):
    """确定性交错：发起在前则删除被拒（在途工作不成为孤儿）；删除在前则
    该会话不能再受理新请求（404），不产生归属已删会话的新运行。"""
    review = pair["clients"][0]
    await login(review, "alice")
    # 交错一：受理在途运行后删除 → 409；释放完成后消息仍可在原会话找回
    session = await new_session(review, "交错一")
    run_id = await chat(review, session, "sm-race-a", prompt="先受理", hold=True)
    await asyncio.sleep(0.2)
    assert (await delete(review, session)).status_code == 409
    await review.post(f"/api/test/runs/{run_id}/release")
    await wait_run(review, run_id, {"succeeded"})
    view = (await review.get(f"/api/sessions/{session}")).json()
    assert any(m["run_id"] == run_id and m["role"] == "assistant"
               for m in view["messages"]), "在途工作完成后仍归属原会话，不是孤儿"
    # 交错二：删除提交后并发发起 → 受理必须失败（404），无新运行产生
    assert (await delete(review, session)).status_code == 200
    results = await asyncio.gather(
        review.post(f"/api/sessions/{session}/turns", json={
            "request_id": "sm-race-b", "scene_id": "review_lab.read_document",
            "prompt": "删除后发起", "page": {"page_id": "review_lab.list",
                                           "object": DOC, "draft": {}},
            "delay_ms": 10}),
        delete(review, session))
    turn_response, delete_again = results
    assert turn_response.status_code == 404
    assert delete_again.status_code == 404  # 已删除：再次删除同样 404
    # 数据库层面：没有归属已删会话的新运行
    import psycopg
    with psycopg.connect(sync_dsn(pair["names"][0]), autocommit=True) as conn:
        count = conn.execute(
            "SELECT count(*) FROM foundation_runs WHERE request_id=%s",
            ("sm-race-b",)).fetchone()[0]
    assert count == 0, "受理失败不得留下运行记录"


async def test_delete_unrelated_session_keeps_page_direct_items(review):
    """删除无关会话不影响页面直接运行及其待确认事项（不删除、不转移）。"""
    # 页面直接候选（无会话）+ 一个无关 Chat 会话
    direct = await propose_note(review, "sm-page-direct", note="页面直接候选")
    unrelated = await new_session(review, "无关会话")
    run_id = await chat(review, unrelated, "sm-unrelated", prompt="无关请求")
    await wait_run(review, run_id, {"succeeded"})
    assert (await delete(review, unrelated)).status_code == 200
    # 页面找回仍列出待确认候选，且可正常确认
    runs = await activity(review, "review_lab.document", DOC["type"], DOC["id"])
    found = [item for item in runs if item["id"] == direct["id"]]
    assert found and found[0]["action"]["status"] == "pending"
    decided = await review.post(f"/api/actions/{direct['action']['id']}/decision",
                                json={"decision": "confirm"})
    assert decided.status_code == 200 and decided.json()["status"] == "committed"
    assert (await review.get("/api/business/documents/001")).json()["version"] == "2"


async def test_deleted_session_keeps_records_and_audit(pair):
    """软删除语义：会话从列表消失，但消息/运行/审计记录保留（可追溯，不物理清除）。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, "留痕会话")
    run_id = await chat(alice, session, "sm-audit", prompt="留痕请求")
    await wait_run(alice, run_id, {"succeeded"})
    await rename(alice, session, "留痕会话（改名）")
    assert (await delete(alice, session)).status_code == 200
    import psycopg
    with psycopg.connect(sync_dsn(pair["names"][0]), autocommit=True) as conn:
        deleted, title = conn.execute(
            "SELECT deleted, title FROM foundation_conversations WHERE id=%s",
            (session,)).fetchone()
        message_count = conn.execute(
            "SELECT count(*) FROM foundation_messages WHERE conversation_id=%s",
            (session,)).fetchone()[0]
        events = [row[0] for row in conn.execute(
            "SELECT event FROM foundation_audit WHERE detail->>'conversation'=%s "
            "ORDER BY id", (session,)).fetchall()]
    assert deleted is True and title == "留痕会话（改名）"
    assert message_count >= 2, "消息记录保留（不随会话删除物理清除）"
    assert "session_renamed" in events and "session_deleted" in events
