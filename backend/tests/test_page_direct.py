"""CF-WO-002：页面直接运行（无会话）与页面找回。

W01：页面经公共入口 `POST /api/runs` 直接发起注册场景——无会话、无消息、
     同一套注册校验/身份权威/快照固定/防重；跨入口（Chat/页面）标识冲突。
W02：`GET /api/pages/{page_id}/runs` 按本人+原页面+原对象找回在途、待确认、
     中断与最近完成运行；确认/拒绝/过期状态与运行一致；用户/实例/对象隔离。
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from conftest import INSTANCES, USERS, client_for, dsn, login, new_session, wait_run
from foundation.data import Message, Run
from foundation.instance import create_instance_app

DOC = {"type": "review_lab.document", "id": "001", "version": "1"}
DOC2 = {"type": "review_lab.document", "id": "002", "version": "1"}
REPORT = {"type": "review_lab.report", "id": "001", "version": "1"}


async def page_run(client, request_id, scene_id, page_id, object_ref=None, draft=None,
                   prompt="", delay_ms=10, hold=False):
    page = {"page_id": page_id, "object": object_ref, "draft": draft or {}}
    if draft and object_ref:
        # 候选场景的非空草稿须携带真实基础版本（与 Chat 入口同一规则）
        page["draft_base_version"] = object_ref["version"]
    response = await client.post("/api/runs", json={
        "request_id": request_id, "scene_id": scene_id, "prompt": prompt,
        "page": page, "delay_ms": delay_ms, "hold_result": hold})
    assert response.status_code == 202, response.text
    return response.json()


async def activity(client, page_id, object_type=None, object_id=None):
    params = {}
    if object_type is not None:
        params["object_type"] = object_type
    if object_id is not None:
        params["object_id"] = object_id
    response = await client.get(f"/api/pages/{page_id}/runs", params=params)
    assert response.status_code == 200, response.text
    return response.json()["runs"]


async def propose_note(client, request_id, note="页面直接候选", object_ref=DOC):
    response = await page_run(client, request_id, "review_lab.suggest_note",
                              "review_lab.document", object_ref, {"note": note})
    run = await wait_run(client, response["id"], {"waiting_action"})
    return run


# --------------------------------------------------------------- W01 页面直接运行

async def test_page_direct_read_no_chat_no_message(review):
    """无对象列表页选中资料后直接运行只读场景：无会话、无消息、结果可查。"""
    response = await page_run(review, "pd-read-1", "review_lab.read_document",
                              "review_lab.list", DOC)
    assert response["replayed"] is False
    run = await wait_run(review, response["id"], {"succeeded"})
    assert run["conversation_id"] is None, "页面直接运行不得绑定会话"
    assert run["result"]["value"]["document"]["id"] == "001"
    # 未创建任何会话，也不存在任何消息
    assert (await review.get("/api/sessions")).json() == []
    # 结果归属原页面/对象：经页面找回入口可查
    runs = await activity(review, "review_lab.list", DOC["type"], DOC["id"])
    assert [item["id"] for item in runs] == [run["id"]]
    assert runs[0]["status"] == "succeeded" and runs[0]["result"]["display"]


async def test_page_direct_propose_confirm_readback(review):
    """候选：未确认零业务写入；确认后正式保存、运行与动作状态一致、页面回读。"""
    before = (await review.get("/api/business/documents/001")).json()
    run = await propose_note(review, "pd-prop-1")
    action = run["action"]
    assert action["status"] == "pending"
    # 未确认：正式数据不变
    assert (await review.get("/api/business/documents/001")).json() == before
    # 不依赖会话/手记 ID：页面找回可看到该待确认候选
    runs = await activity(review, "review_lab.document", DOC["type"], DOC["id"])
    found = [item for item in runs if item["id"] == run["id"]]
    assert found and found[0]["action"]["status"] == "pending"
    # 确认：正式写入，运行/动作状态一致
    decided = await review.post(f"/api/actions/{action['id']}/decision",
                                json={"decision": "confirm"})
    assert decided.status_code == 200 and decided.json()["status"] == "committed"
    saved = (await review.get("/api/business/documents/001")).json()
    assert saved["note"] == "[审阅建议] 页面直接候选" and saved["version"] == "2"
    final = (await review.get(f"/api/runs/{run['id']}")).json()
    assert final["status"] == "succeeded" and final["action"]["status"] == "committed"
    # 重复确认：重放既有回执，不重复业务效果
    again = await review.post(f"/api/actions/{action['id']}/decision",
                              json={"decision": "confirm"})
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert (await review.get("/api/business/documents/001")).json()["version"] == "2"
    # 相反决定冲突
    conflict = await review.post(f"/api/actions/{action['id']}/decision",
                                 json={"decision": "reject"})
    assert conflict.status_code == 409
    # 全程无会话产生
    assert (await review.get("/api/sessions")).json() == []


async def test_page_direct_reject_and_replay(review):
    run = await propose_note(review, "pd-rej-1")
    action = run["action"]
    decided = await review.post(f"/api/actions/{action['id']}/decision",
                                json={"decision": "reject"})
    assert decided.status_code == 200 and decided.json()["status"] == "rejected"
    final = (await review.get(f"/api/runs/{run['id']}")).json()
    assert final["status"] == "rejected"
    assert (await review.get("/api/business/documents/001")).json()["note"] == "原始备注"
    replay = await review.post(f"/api/actions/{action['id']}/decision",
                               json={"decision": "reject"})
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    conflict = await review.post(f"/api/actions/{action['id']}/decision",
                                 json={"decision": "confirm"})
    assert conflict.status_code == 409


async def test_page_direct_stale_on_version_change(review):
    """确认时对象已被更新：动作 stale、运行 stale、不覆盖新事实。"""
    run = await propose_note(review, "pd-stale-1")
    action = run["action"]
    bumped = await review.post("/api/domain/operations/review_lab.save_note",
                               json={"id": "001", "version": "1", "note": "他人已更新"})
    assert bumped.status_code == 200
    decided = await review.post(f"/api/actions/{action['id']}/decision",
                                json={"decision": "confirm"})
    assert decided.status_code == 409
    record = (await review.get(f"/api/actions/{action['id']}")).json()
    assert record["status"] == "stale"
    final = (await review.get(f"/api/runs/{run['id']}")).json()
    assert final["status"] == "stale"
    assert (await review.get("/api/business/documents/001")).json()["note"] == "他人已更新"


async def test_page_direct_scene_failure_visible(review):
    """场景步骤失败：运行明确 failed、有错误、不产生候选、业务数据不变。"""
    response = await page_run(review, "pd-fail-1", "review_lab.suggest_note",
                              "review_lab.document", DOC, {"note": "包含违禁词的草稿"})
    run = await wait_run(review, response["id"], {"failed"})
    assert run["action"] is None and "合规" in run["error"]
    assert (await review.get("/api/business/documents/001")).json()["note"] == "原始备注"
    runs = await activity(review, "review_lab.document", DOC["type"], DOC["id"])
    found = [item for item in runs if item["id"] == run["id"]]
    assert found and found[0]["status"] == "failed" and "合规" in found[0]["error"]


# --------------------------------------------------------------- 防重与跨入口

async def test_dedup_same_input_replay(review):
    """页面重发同一请求标识与相同输入：找回同一运行，不重复执行。"""
    first = await page_run(review, "pd-dup-1", "review_lab.read_document",
                           "review_lab.list", DOC)
    second = await page_run(review, "pd-dup-1", "review_lab.read_document",
                            "review_lab.list", DOC)
    assert second == {"id": first["id"], "replayed": True}
    await wait_run(review, first["id"], {"succeeded"})
    runs = await activity(review, "review_lab.list", DOC["type"], DOC["id"])
    assert len([item for item in runs if item["id"] == first["id"]]) == 1


async def test_dedup_conflict_different_input(review):
    await page_run(review, "pd-dup-2", "review_lab.read_document",
                   "review_lab.list", DOC)
    conflict = await review.post("/api/runs", json={
        "request_id": "pd-dup-2", "scene_id": "review_lab.read_document", "prompt": "",
        "page": {"page_id": "review_lab.list", "object": DOC2, "draft": {}},
        "delay_ms": 10, "hold_result": False})
    assert conflict.status_code == 409


async def test_dedup_cross_entry_conflict(review):
    """同一请求标识跨入口（页面直接 vs Chat）复用：明确冲突，不串运行。"""
    await page_run(review, "pd-dup-3", "review_lab.read_document",
                   "review_lab.list", DOC)
    session = await new_session(review)
    via_chat = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "pd-dup-3", "scene_id": "review_lab.read_document",
        "prompt": "同一标识改走 Chat",
        "page": {"page_id": "review_lab.list", "object": DOC, "draft": {}},
        "delay_ms": 10, "hold_result": False})
    assert via_chat.status_code == 409
    # 反向：Chat 先用过的标识，页面直接入口同样冲突
    via_chat_ok = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "pd-dup-4", "scene_id": "review_lab.read_document",
        "prompt": "Chat 先发",
        "page": {"page_id": "review_lab.list", "object": DOC, "draft": {}},
        "delay_ms": 10, "hold_result": False})
    assert via_chat_ok.status_code == 202
    via_page = await review.post("/api/runs", json={
        "request_id": "pd-dup-4", "scene_id": "review_lab.read_document", "prompt": "",
        "page": {"page_id": "review_lab.list", "object": DOC, "draft": {}},
        "delay_ms": 10, "hold_result": False})
    assert via_page.status_code == 409


# --------------------------------------------------------------- W02 找回与隔离

async def test_activity_object_user_instance_isolation(pair):
    """同一页面不同对象、同一实例不同用户、另一实例之间不能串用。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    run1 = (await page_run(alice, "iso-1", "review_lab.read_document",
                           "review_lab.list", DOC))["id"]
    run2 = (await page_run(alice, "iso-2", "review_lab.read_document",
                           "review_lab.list", DOC2))["id"]
    await wait_run(alice, run1, {"succeeded"})
    await wait_run(alice, run2, {"succeeded"})
    # 不同对象（类型+ID 一起匹配）：各自只看到自己的运行
    ids1 = [item["id"] for item in await activity(alice, "review_lab.list",
                                                  DOC["type"], DOC["id"])]
    ids2 = [item["id"] for item in await activity(alice, "review_lab.list",
                                                  DOC2["type"], DOC2["id"])]
    assert ids1 == [run1] and ids2 == [run2]
    # 同一实例另一用户：看不到 alice 的运行
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as bob_client:
        await login(bob_client, "bob")
        assert await activity(bob_client, "review_lab.list", DOC["type"], DOC["id"]) == []
        bob_run = (await page_run(bob_client, "iso-bob-1", "review_lab.read_document",
                                  "review_lab.list", DOC))["id"]
        await wait_run(bob_client, bob_run, {"succeeded"})
        assert [item["id"] for item in await activity(
            bob_client, "review_lab.list", DOC["type"], DOC["id"])] == [bob_run]
    ids1_after = [item["id"] for item in await activity(alice, "review_lab.list",
                                                        DOC["type"], DOC["id"])]
    assert ids1_after == [run1], "其他用户的运行不得串入"
    # 另一实例：页面/对象标识在对方实例不可查，运行互不可见
    pricing = pair["clients"][1]
    await login(pricing, "alice")
    missing = await pricing.get(f"/api/pages/review_lab.list/runs",
                                params={"object_type": DOC["type"], "object_id": DOC["id"]})
    assert missing.status_code == 404
    assert await activity(alice, "review_lab.list", DOC["type"], DOC["id"]) != []
    review_other = await alice.get("/api/pages/pricing_lab.board/runs")
    assert review_other.status_code == 404


async def test_no_object_page_direct_run(pricing, review):
    """无对象页面：只读场景可运行；携带对象/草稿明确拒绝。"""
    response = await page_run(pricing, "pd-board-1", "pricing_lab.board_summary",
                              "pricing_lab.board")
    run = await wait_run(pricing, response["id"], {"succeeded"})
    assert run["snapshot"]["object"] is None
    assert run["result"]["value"], "看板汇总应返回结构化结果"
    runs = await activity(pricing, "pricing_lab.board")
    assert [item["id"] for item in runs] == [run["id"]]
    with_object = await pricing.post("/api/runs", json={
        "request_id": "pd-board-2", "scene_id": "pricing_lab.board_summary", "prompt": "",
        "page": {"page_id": "pricing_lab.board",
                 "object": {"type": "pricing_lab.quote", "id": "Q101", "version": "1"},
                 "draft": {}},
        "delay_ms": 10, "hold_result": False})
    assert with_object.status_code == 422
    with_draft = await pricing.post("/api/runs", json={
        "request_id": "pd-board-3", "scene_id": "pricing_lab.board_summary", "prompt": "",
        "page": {"page_id": "pricing_lab.board", "object": None, "draft": {"x": 1}},
        "delay_ms": 10, "hold_result": False})
    assert with_draft.status_code == 422
    # W03 接入练习场景：review_lab 概览页（无对象）只读运行
    digest = await page_run(review, "pd-ovw-1", "review_lab.overview_digest",
                            "review_lab.overview")
    done = await wait_run(review, digest["id"], {"succeeded"})
    assert done["result"]["value"]["digest"]["documents"] == 6
    runs = await activity(review, "review_lab.overview")
    assert [item["id"] for item in runs] == [done["id"]]


async def test_recovery_after_relogin_and_restart(pair):
    """刷新/重登/进程重启后：待确认事项按原页面、对象和用户找回；
    中断运行如实标记，不自动重做。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    run = await propose_note(alice, "pd-rec-1")
    action_id = run["action"]["id"]
    # 挂起一个运行（进程重启时仍在 accepted → 应标为 interrupted）
    held = (await page_run(alice, "pd-rec-2", "review_lab.read_document",
                           "review_lab.list", DOC, hold=True))["id"]
    # 退出重新登录：待确认候选仍在，可找回并处理
    await alice.post("/api/auth/logout")
    await login(alice, "alice")
    runs = await activity(alice, "review_lab.document", DOC["type"], DOC["id"])
    found = [item for item in runs if item["action"] and item["action"]["id"] == action_id]
    assert found and found[0]["action"]["status"] == "pending"
    # 真实进程重启（新进程装配同一数据库）：进行中运行标记 interrupted，
    # 已持久化的待确认动作保留可找回
    instance, root = INSTANCES[0]
    restarted = create_instance_app(instance, root, dsn(pair["names"][0]),
                                    synthetic_users=USERS)
    async with restarted.router.lifespan_context(restarted):
        # 重启已完成中断标记后释放原进程的测试屏障：原运行看到
        # interrupted 状态不再继续写结果（不自动重做）
        await alice.post(f"/api/test/runs/{held}/release")
        async with await client_for(restarted, base="http://127.0.0.1:15201") as client:
            await login(client, "alice")
            held_run = (await client.get(f"/api/runs/{held}")).json()
            assert held_run["status"] == "interrupted", "中断运行不得伪装成功或自动重做"
            runs = await activity(client, "review_lab.list", DOC["type"], DOC["id"])
            states = {item["id"]: item["status"] for item in runs}
            assert states[held] == "interrupted"
            pending = await activity(client, "review_lab.document", DOC["type"], DOC["id"])
            found = [item for item in pending
                     if item["action"] and item["action"]["id"] == action_id]
            assert found and found[0]["action"]["status"] == "pending"
            # 重启后确认仍可用：正式保存且运行状态一致
            decided = await client.post(f"/api/actions/{action_id}/decision",
                                        json={"decision": "confirm"})
            assert decided.status_code == 200 and decided.json()["status"] == "committed"
            final = (await client.get(f"/api/runs/{run['id']}")).json()
            assert final["status"] == "succeeded"
            saved = (await client.get("/api/business/documents/001")).json()
            assert saved["note"] == "[审阅建议] 页面直接候选"
    # 原进程中被释放屏障的运行看到 interrupted 状态后不再继续写结果
    await asyncio.sleep(0.3)
    async with pair["apps"][0].state.sessions() as db:
        persisted = (await db.execute(select(Run).where(Run.id == held))).scalar_one()
        assert persisted.status == "interrupted"


async def test_chat_origin_candidates_also_recoverable(review):
    """既有 Chat 候选：会话内消息不变，同时可按页面/对象从服务端找回处理。"""
    session = await new_session(review)
    response = await review.post(f"/api/sessions/{session}/turns", json={
        "request_id": "chat-rec-1", "scene_id": "review_lab.suggest_note",
        "prompt": "会话内候选",
        "page": {"page_id": "review_lab.document", "object": DOC,
                 "draft": {"note": "会话候选备注"}, "draft_base_version": "1"},
        "delay_ms": 10, "hold_result": False})
    assert response.status_code == 202
    run = await wait_run(review, response.json()["id"], {"waiting_action"})
    # 页面找回（不打开会话）也能看到并处理该待确认候选
    runs = await activity(review, "review_lab.document", DOC["type"], DOC["id"])
    found = [item for item in runs if item["id"] == run["id"]]
    assert found and found[0]["action"]["status"] == "pending"
    decided = await review.post(f"/api/actions/{run['action']['id']}/decision",
                                json={"decision": "reject"})
    assert decided.status_code == 200
    # 会话内消息与运行状态保持正确
    conversation = (await review.get(f"/api/sessions/{session}")).json()
    assert [m["role"] for m in conversation["messages"]] == ["user", "assistant", "assistant"]
    final = [item for item in conversation["runs"] if item["id"] == run["id"]][0]
    assert final["status"] == "rejected"


async def test_page_direct_registration_errors(review):
    """页面/场景未注册、归属不符、对象类型不匹配：明确可诊断拒绝。"""
    base = {"request_id": "pd-err", "prompt": "", "delay_ms": 10, "hold_result": False}
    unknown_scene = await review.post("/api/runs", json={**base,
        "scene_id": "review_lab.nope",
        "page": {"page_id": "review_lab.list", "object": DOC, "draft": {}}})
    assert unknown_scene.status_code == 422
    wrong_page = await review.post("/api/runs", json={**base,
        "scene_id": "review_lab.suggest_note",  # 该场景未声明用于列表页
        "page": {"page_id": "review_lab.list", "object": DOC, "draft": {}}})
    assert wrong_page.status_code == 422
    wrong_object = await review.post("/api/runs", json={**base,
        "scene_id": "review_lab.read_document",
        "page": {"page_id": "review_lab.list", "object": REPORT, "draft": {}}})
    assert wrong_object.status_code == 422
    unknown_page = await review.post("/api/runs", json={**base,
        "scene_id": "review_lab.read_document",
        "page": {"page_id": "review_lab.nope", "object": DOC, "draft": {}}})
    assert unknown_page.status_code == 422
    # 找回入口同样的注册/对象校验
    assert (await review.get("/api/pages/review_lab.nope/runs")).status_code == 404
    assert (await review.get("/api/pages/review_lab.list/runs")).status_code == 422
    assert (await review.get("/api/pages/review_lab.overview/runs",
                             params={"object_type": DOC["type"],
                                     "object_id": DOC["id"]})).status_code == 422
    assert (await review.get("/api/pages/review_lab.list/runs",
                             params={"object_type": REPORT["type"],
                                     "object_id": "001"})).status_code == 422


async def test_late_result_stays_with_original_object(review):
    """切对象后迟到的结果仍归属原对象；回到原对象可找回已保存结果。"""
    held = (await page_run(review, "pd-late-1", "review_lab.read_document",
                           "review_lab.list", DOC, hold=True))["id"]
    await asyncio.sleep(0.2)  # 运行已开始但结果被屏障挂起
    # 用户此时切到对象 002：迟到结果不得显示为 002 的
    await review.post(f"/api/test/runs/{held}/release")
    run = await wait_run(review, held, {"succeeded"})
    assert run["snapshot"]["object"]["id"] == "001"
    ids2 = [item["id"] for item in await activity(review, "review_lab.list",
                                                  DOC2["type"], DOC2["id"])]
    assert held not in ids2
    # 回到原对象：已保存结果可找回
    ids1 = [item["id"] for item in await activity(review, "review_lab.list",
                                                  DOC["type"], DOC["id"])]
    assert held in ids1
    found = [item for item in await activity(review, "review_lab.list",
                                             DOC["type"], DOC["id"]) if item["id"] == held][0]
    assert found["status"] == "succeeded" and found["result"]["display"]


async def test_messages_never_created_for_page_runs(pair):
    """页面直接运行（含失败与确认）：任何时刻都不产生 Chat 消息记录。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    run = await propose_note(alice, "pd-nomsg-1")
    ok = await page_run(alice, "pd-nomsg-2", "review_lab.read_document",
                        "review_lab.list", DOC)
    await wait_run(alice, ok["id"], {"succeeded"})
    decided = await alice.post(f"/api/actions/{run['action']['id']}/decision",
                               json={"decision": "confirm"})
    assert decided.status_code == 200
    async with pair["apps"][0].state.sessions() as db:
        rows = (await db.execute(select(Message))).scalars().all()
    assert rows == [], "页面直接运行不得产生任何 Chat 消息记录"
