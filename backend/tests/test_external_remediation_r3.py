"""CF-WO-005 R3-01/F05：不采用后迟到的重复刷新不改变已完成调用。

确定性屏障使两个刷新中的第一个结果映射晚到：第二次先映射成候选，用户随后
选择不采用；第一个迟到的刷新必须识别同一调用已完成处理——不回退待核对、
不覆盖拒绝决定、不产生新候选、远端 POST 仍为 1。真正失败/未知保留待核对。
"""

from __future__ import annotations

import asyncio
import os

import pytest

from conftest import (INSTANCES, USERS, client_for, dsn, doc_snapshot, login,
                      new_session, wait_run)

pytestmark = pytest.mark.asyncio


async def start_async(client, session, request_id: str, note: str,
                      version: str = "1"):
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "review_lab.remote_review_task",
        "prompt": "外部复核", "page": doc_snapshot("001", version, note), "delay_ms": 5})
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def refresh(client, run_id: str) -> dict:
    response = await client.post(f"/api/runs/{run_id}/external-refresh")
    assert response.status_code == 200, response.text
    return response.json()


async def test_late_refresh_after_reject_keeps_truth(db_names, standin):
    os.environ["CF_EXTERNAL_DOC_EXCHANGE"] = standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    from foundation.instance import create_instance_app
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            async with await client_for(app) as client:
                await login(client, "alice")
                domain = app.state.domain
                original = domain.map_external_review
                state = {"first": True}

                async def slow_first(db2, actor, context):
                    if state["first"]:
                        state["first"] = False
                        await asyncio.sleep(1.5)  # 屏障：让第二次刷新先完成映射
                    return await original(db2, actor, context)
                domain.map_external_review = slow_first
                try:
                    session = await new_session(client, "R3 拒绝后迟到刷新")
                    run_id = await start_async(client, session, "r3-late-1",
                                               note="拒绝后迟到复核")
                    run = await wait_run(client, run_id, {"waiting_external"})
                    task_id = run["external_calls"][0]["task_id"]
                    # 远端完成；慢查询屏障使两次刷新都取得同一份完成结果
                    await standin["client"].post(f"/test/tasks/{task_id}/complete")
                    await standin["client"].post("/test/query-sleep", params={"ms": "600"})
                    first_task = asyncio.create_task(refresh(client, run_id))
                    await asyncio.sleep(0.8)
                    second = await refresh(client, run_id)
                    # 第二个已落为待确认候选（其映射未被屏障延迟）
                    view = second["run"]
                    assert view["status"] == "waiting_action"
                    action_id = view["action"]["id"]
                    # 用户选择不采用（在第一次刷新映射仍在途时）
                    rejected = await client.post(
                        f"/api/actions/{action_id}/decision",
                        json={"decision": "reject"})
                    assert rejected.status_code == 200 \
                        and rejected.json()["status"] == "rejected"
                    await wait_run(client, run_id, {"rejected"})
                    first = await first_task
                    # 迟到刷新：识别同一调用已完成处理，不回退待核对、不覆盖决定
                    views = [(await client.get(f"/api/runs/{run_id}")).json()]
                    notes = first["refresh"] + second["refresh"]
                    assert not any("无法安全落回" in n for n in notes), \
                        "迟到刷新不再误提示结果无法落回（F05）"
                    final = views[0]
                    assert final["status"] == "rejected", "不采用决定不被覆盖"
                    assert final["action"]["status"] == "rejected"
                    assert final["external_calls"][0]["status"] == "succeeded", \
                        "迟到刷新不把已完成调用回退为待核对"
                    stats = (await standin["client"].get("/test/stats")).json()
                    assert stats["posts"]["/tasks"] == 1, "远端只被提交一次"
                    doc = (await client.get("/api/business/documents/001")).json()
                    assert doc["version"] == "1" and doc["note"] == "原始备注", \
                        "本地正式事实未写"
                    # 拒绝后再刷新：如实展示、不再产生新候选
                    again = await refresh(client, run_id)
                    assert again["run"]["action"]["status"] == "rejected"
                    assert again["run"]["external_calls"][0]["status"] == "succeeded"
                    assert any("重复/迟到刷新" in n or "已完成处理" in n
                               or "无处理中" in n for n in (first["refresh"] + again["refresh"]))
                    stats = (await standin["client"].get("/test/stats")).json()
                    assert stats["posts"]["/tasks"] == 1
                finally:
                    domain.map_external_review = original
    finally:
        os.environ.pop("CF_EXTERNAL_DOC_EXCHANGE", None)


async def test_confirm_after_double_refresh_then_reject_second_result_stays(
        db_names, standin):
    """已完成后连续刷新→拒绝：迟到的刷新不生成第二个候选，后续保持真实状态。"""
    os.environ["CF_EXTERNAL_DOC_EXCHANGE"] = standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    from foundation.instance import create_instance_app
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            async with await client_for(app) as client:
                await login(client, "alice")
                session = await new_session(client, "R3 完成后拒绝")
                run_id = await start_async(client, session, "r3-after-1",
                                           note="完成后拒绝复核")
                run = await wait_run(client, run_id, {"waiting_external"})
                task_id = run["external_calls"][0]["task_id"]
                await standin["client"].post(f"/test/tasks/{task_id}/complete")
                first, second = await asyncio.gather(
                    refresh(client, run_id), refresh(client, run_id))
                view = (await client.get(f"/api/runs/{run_id}")).json()
                assert view["status"] == "waiting_action"
                action_id = view["action"]["id"]
                # 拒绝后到再查询：原终端不变
                rejected = await client.post(f"/api/actions/{action_id}/decision",
                                             json={"decision": "reject"})
                assert rejected.status_code == 200
                late = await refresh(client, run_id)
                assert late["run"]["action"]["status"] == "rejected"
                assert late["run"]["external_calls"][0]["status"] == "succeeded"
                stats = (await standin["client"].get("/test/stats")).json()
                assert stats["posts"]["/tasks"] == 1
    finally:
        os.environ.pop("CF_EXTERNAL_DOC_EXCHANGE", None)
