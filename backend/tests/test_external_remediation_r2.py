"""CF-WO-005 R2-01/F04：同一已完成任务被并发/重复刷新时保持一致。

确定性构造两个刷新请求并行取得同一远端完成结果（替身查询延迟屏障，仅定次序）：
只有一个候选/结果，调用不跳到待核对、不误提示"无法安全落回"、远端 POST 仍为 1；
重复刷新（确认前/确认后）不重构建；真正映射失败仍保留待核对边界。
"""

from __future__ import annotations

import asyncio
import os

import httpx
import pytest

from conftest import (INSTANCES, USERS, client_for, dsn, doc_snapshot, login,
                      new_session, wait_run)

pytestmark = pytest.mark.asyncio


async def start_async(client, session, request_id: str, note: str = "并发刷新复核",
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


async def test_concurrent_refresh_of_same_completed_task_is_idempotent(db_names,
                                                                       standin):
    os.environ["CF_EXTERNAL_DOC_EXCHANGE"] = standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    from foundation.instance import create_instance_app
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            async with await client_for(app) as client:
                await login(client, "alice")
                session = await new_session(client, "R2 并发刷新")
                run_id = await start_async(client, session, "r2-conc-1")
                run = await wait_run(client, run_id, {"waiting_external"})
                task_id = run["external_calls"][0]["task_id"]

                # 远端完成；屏障使两个刷新同时取得同一份完成结果
                await standin["client"].post(f"/test/tasks/{task_id}/complete")
                await standin["client"].post("/test/query-sleep", params={"ms": "800"})
                first, second = await asyncio.gather(
                    refresh(client, run_id), refresh(client, run_id))
                notes = first["refresh"] + second["refresh"]
                assert not any("无法安全落回" in n for n in notes), \
                    "并发刷新不再产生误导提示（F04）"
                assert any(("待确认候选" in n) or ("同一候选" in n) or ("已完成" in n)
                           for n in notes)

                run_view = (await client.get(f"/api/runs/{run_id}")).json()
                assert run_view["status"] == "waiting_action"
                assert run_view["external_calls"][0]["status"] == "succeeded", \
                    "并发刷新不把已处理调用误标为待核对"
                assert run_view["action"] is not None and run_view["action"]["payload"]
                stats = (await standin["client"].get("/test/stats")).json()
                assert stats["posts"]["/tasks"] == 1, "并发只查原任务，远端提交仍为 1"

                # 重复刷新（确认前）：不再制造第二个候选或持久待核对
                again = await refresh(client, run_id)
                after = again["run"]
                assert after["status"] == "waiting_action" \
                    and after["action"]["id"] == run_view["action"]["id"]
                assert after["external_calls"][0]["status"] == "succeeded"

                # 确认保存后：运行/动作/调用一致；继续刷新不重构建、不误标
                decided = await client.post(
                    f"/api/actions/{after['action']['id']}/decision",
                    json={"decision": "confirm"})
                assert decided.status_code == 200
                final = await wait_run(client, run_id, {"succeeded"})
                doc = (await client.get("/api/business/documents/001")).json()
                assert doc["note"] == "[外部复核] 并发刷新复核" and doc["version"] == "2"
                after_confirm = await refresh(client, run_id)
                assert after_confirm["run"]["status"] == "succeeded"
                assert after_confirm["run"]["external_calls"][0]["status"] == "succeeded"
                assert any("无处理中" in n or "已完成" in n for n in after_confirm["refresh"])
                stats = (await standin["client"].get("/test/stats")).json()
                assert stats["posts"]["/tasks"] == 1

                # 其他用户对该事项不可读/不可刷新（隔离保持）
                bob_client = await client_for(app)
                async with bob_client as bob:
                    await login(bob, "bob")
                    assert (await bob.get(f"/api/runs/{run_id}")).status_code == 404
                    assert (await bob.post(f"/api/runs/{run_id}/external-refresh")) \
                                       .status_code == 404
    finally:
        os.environ.pop("CF_EXTERNAL_DOC_EXCHANGE", None)


async def test_concurrent_refresh_with_mapping_still_keeps_failure_semantics(
        db_names, standin):
    """真正映射失败仍保留待核对边界：并发刷新不重构建，也不一律显示成功。"""
    os.environ["CF_EXTERNAL_DOC_EXCHANGE"] = standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    from foundation.instance import create_instance_app
    from foundation.contracts import DomainError
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            async with await client_for(app) as client:
                await login(client, "alice")
                domain = app.state.domain
                original = domain.map_external_review

                async def failing(db, actor, context):
                    raise DomainError("合成注入：结果处理器失败")
                domain.map_external_review = failing
                try:
                    session = await new_session(client, "R2 并发失败")
                    run_id = await start_async(client, session, "r2-conc-fail",
                                               note="并发映射失败")
                    run = await wait_run(client, run_id, {"waiting_external"})
                    task_id = run["external_calls"][0]["task_id"]
                    await standin["client"].post(f"/test/tasks/{task_id}/complete")
                    await standin["client"].post("/test/query-sleep", params={"ms": "800"})
                    first, second = await asyncio.gather(
                        refresh(client, run_id), refresh(client, run_id))
                    run_view = (await client.get(f"/api/runs/{run_id}")).json()
                    assert run_view["status"] == "needs_review"
                    assert run_view["external_calls"][0]["status"] == "needs_review"
                    assert run_view["action"] is None
                    notes = first["refresh"] + second["refresh"]
                    assert any("无法安全落回" in n or "待核对" in n for n in notes), \
                        "真实映射失败仍如实提示待核对（不一律显示成功）"
                    stats = (await standin["client"].get("/test/stats")).json()
                    assert stats["posts"]["/tasks"] == 1
                finally:
                    domain.map_external_review = original
                # 恢复映射后同一编号再查完成——并发补偿路径不动
                result = await refresh(client, run_id)
                assert result["run"]["status"] == "waiting_action"
                assert result["run"]["external_calls"][0]["status"] == "succeeded"
                stats = (await standin["client"].get("/test/stats")).json()
                assert stats["posts"]["/tasks"] == 1
    finally:
        os.environ.pop("CF_EXTERNAL_DOC_EXCHANGE", None)


async def test_concurrent_refresh_before_remote_done_keeps_pending(db_names,
                                                                   standin):
    """远端未完成时并发刷新：两次都只是查询，不提交、不伪完成。"""
    os.environ["CF_EXTERNAL_DOC_EXCHANGE"] = standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    from foundation.instance import create_instance_app
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            async with await client_for(app) as client:
                await login(client, "alice")
                session = await new_session(client, "R2 并发待处理")
                run_id = await start_async(client, session, "r2-conc-pending",
                                           note="并发待处理")
                run = await wait_run(client, run_id, {"waiting_external"})
                await standin["client"].post("/test/query-sleep", params={"ms": "500"})
                first, second = await asyncio.gather(
                    refresh(client, run_id), refresh(client, run_id))
                run_view = (await client.get(f"/api/runs/{run_id}")).json()
                assert run_view["status"] == "waiting_external"
                assert run_view["external_calls"][0]["status"] == "accepted"
                notes = first["refresh"] + second["refresh"]
                assert all("仍在处理中" in n for n in notes)
                stats = (await standin["client"].get("/test/stats")).json()
                assert stats["posts"]["/tasks"] == 1 and stats["gets"] >= 2
    finally:
        os.environ.pop("CF_EXTERNAL_DOC_EXCHANGE", None)
