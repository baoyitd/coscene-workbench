"""CF-WO-025 Part A：确认后异步远端正式效果的合成回归。"""

from __future__ import annotations

import asyncio
import json
import shutil
import time

import psycopg
import pytest

from conftest import INSTANCES, ROOT, USERS, client_for, dsn, login, new_session, sync_dsn, wait_run
from foundation.contracts import ContractError, InstanceConfig, read_manifest
from foundation.external import ExternalAdapter, ExternalCall, ExternalRejected, ExternalUncertain
from foundation.instance import create_instance_app

pytestmark = pytest.mark.asyncio


@pytest.fixture
def async_package(tmp_path):
    """只复制清单和页面；临时领域代码复用现有资料领域且从不改产品原包。"""
    source = ROOT / "backend/domains/review_lab"
    package = tmp_path / "review_lab"
    shutil.copytree(source, package, ignore=shutil.ignore_patterns("__pycache__"))
    path = package / "manifest.json"
    manifest = json.loads(path.read_text())
    for item in manifest["external_services"]:
        if item["id"] == "review_lab.publish_service":
            item["mode"] = "async"
            item["lookup_by_request"] = True
    path.write_text(json.dumps(manifest, ensure_ascii=False))
    return package


async def propose(client, request_id="wo025-proposal", session=None):
    body = {"request_id": request_id, "scene_id": "review_lab.propose_publish",
            "page": {"page_id": "review_lab.document",
                     "object": {"type": "review_lab.document", "id": "001", "version": "1"},
                     "draft": {"note": "异步正式变更样本"}, "draft_base_version": "1"},
            "delay_ms": 5}
    if session:
        body["prompt"] = "提交合成远端变更"
        response = await client.post(f"/api/sessions/{session}/turns", json=body)
    else:
        response = await client.post("/api/runs", json=body)
    assert response.status_code == 202, response.text
    return await wait_run(client, response.json()["id"], {"waiting_action"})


async def accepted(client, run_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        run = (await client.get(f"/api/runs/{run_id}")).json()
        calls = run.get("external_calls") or []
        if calls and calls[0]["status"] == "accepted":
            return run, calls[0]
        await asyncio.sleep(.05)
    raise AssertionError(f"异步调用未受理: {run}")


def receipt(note="异步正式变更样本", object_id="001", version=1):
    return {"entry": {"object_id": object_id, "published_version": version,
                      "note": note, "receipt_id": "synthetic-async-001"}}


@pytest.fixture
def async_instance(standin):
    instance = INSTANCES[0][0]
    return InstanceConfig(id=instance.id, package=instance.package,
                          external_services={"doc_exchange": standin["base"]})


async def test_async_formal_lifecycle_reject_and_concurrent_confirm(async_package, async_instance, db_names, standin):
    app = create_instance_app(async_instance, async_package, dsn(db_names()), synthetic_users=USERS)
    remote = standin["client"]
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            rejected = await propose(client, "wo025-reject")
            assert (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 0
            assert (await client.post(f"/api/actions/{rejected['action']['id']}/decision", json={"decision":"reject"})).status_code == 200
            assert (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 0
            run = await propose(client, "wo025-confirm")
            action = run["action"]["id"]
            assert (await client.post(f"/api/test/actions/{action}/arm-send-hold")).status_code == 200
            decisions = await asyncio.gather(*[client.post(f"/api/actions/{action}/decision", json={"decision":"confirm"}) for _ in range(2)])
            assert all(r.status_code == 200 for r in decisions)
            assert sorted(r.json()["replayed"] for r in decisions) == [False, True]
            assert (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 0
            call_id = decisions[0].json()["receipt"]["external_call"]
            assert (await client.post(f"/api/test/external/calls/{call_id}/release")).status_code == 200
            running, call = await accepted(client, run["id"])
            assert running["status"] == "waiting_external" and running["action"]["status"] == "external_pending"
            assert call["task_id"] and (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 1
            response = await client.post(f"/api/runs/{run['id']}/external-refresh")
            assert any("仍在处理中" in item for item in response.json()["refresh"])
            assert (await remote.post(f"/test/tasks/{call['task_id']}/complete", json=receipt())).status_code == 200
            response = await client.post(f"/api/runs/{run['id']}/external-refresh")
            assert response.status_code == 200
            final = await wait_run(client, run["id"], {"succeeded"})
            assert final["action"]["status"] == "external_succeeded"
            assert final["action"]["receipt"]["external"]["entry"] == receipt()["entry"]
            assert (await client.post(f"/api/actions/{action}/decision", json={"decision":"confirm"})).json()["replayed"]
            assert (await client.post(f"/api/runs/{run['id']}/external-refresh")).status_code == 200
            assert (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_async_formal_bad_receipt_is_needs_review(async_package, async_instance, db_names, standin):
    app = create_instance_app(async_instance, async_package, dsn(db_names()), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            run = await propose(client, "wo025-bad-receipt")
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            _, call = await accepted(client, run["id"])
            await standin["client"].post(f"/test/tasks/{call['task_id']}/complete", json=receipt(object_id="002"))
            refreshed = await client.post(f"/api/runs/{run['id']}/external-refresh")
            assert refreshed.json()["run"]["status"] == "needs_review"
            assert refreshed.json()["run"]["action"]["status"] == "needs_review"
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_async_accepted_survives_restart(async_package, async_instance, db_names, standin):
    database = dsn(db_names())
    app = create_instance_app(async_instance, async_package, database, synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            session = await new_session(client)
            run = await propose(client, "wo025-restart", session=session)
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            _, call = await accepted(client, run["id"])
            task = call["task_id"]
    restarted = create_instance_app(async_instance, async_package, database, synthetic_users=USERS)
    async with restarted.router.lifespan_context(restarted):
        async with await client_for(restarted) as client:
            await login(client, "alice")
            current = (await client.get(f"/api/runs/{run['id']}")).json()
            assert current["status"] == "waiting_external" and current["external_calls"][0]["task_id"] == task
            assert (await client.delete(f"/api/sessions/{session}")).status_code == 409
            await standin["client"].post(f"/test/tasks/{task}/complete", json=receipt())
            await client.post(f"/api/runs/{run['id']}/external-refresh")
            assert (await wait_run(client, run["id"], {"succeeded"}))["action"]["status"] == "external_succeeded"
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_async_accepted_interrupted_window_recovers(async_package, async_instance, db_names, standin):
    name = db_names()
    app = create_instance_app(async_instance, async_package, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            run = await propose(client, "wo025-accepted-window")
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            _, call = await accepted(client, run["id"])
            with psycopg.connect(sync_dsn(name), autocommit=True) as conn:
                conn.execute("UPDATE foundation_runs SET status='running' WHERE id=%s", (run["id"],))
    restarted = create_instance_app(async_instance, async_package, dsn(name), synthetic_users=USERS)
    async with restarted.router.lifespan_context(restarted):
        async with await client_for(restarted) as client:
            await login(client, "alice")
            recovered = (await client.get(f"/api/runs/{run['id']}")).json()
            assert recovered["status"] == "waiting_external"
            assert recovered["external_calls"][0]["task_id"] == call["task_id"]
            assert recovered["action"]["status"] == "external_pending"
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_async_submission_unknown_can_find_original_request(async_package, async_instance, db_names, standin):
    app = create_instance_app(async_instance, async_package, dsn(db_names()), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            run = await propose(client, "wo025-unknown")
            adapter = app.state.external_adapter
            submit = adapter.submit

            async def lost_response(call):
                await submit(call)  # 远端实际受理，故障仅注入响应丢失
                raise ExternalUncertain("合成响应丢失")

            adapter.submit = lost_response
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            current = await wait_run(client, run["id"], {"needs_review"})
            assert current["action"]["status"] == "needs_review"
            assert current["external_calls"][0]["task_id"] is None
            adapter.submit = submit
            recovered = (await client.post(f"/api/runs/{run['id']}/external-refresh")).json()["run"]
            assert recovered["status"] == "waiting_external"
            task = recovered["external_calls"][0]["task_id"]
            assert task
            await standin["client"].post(f"/test/tasks/{task}/complete", json=receipt())
            await client.post(f"/api/runs/{run['id']}/external-refresh")
            assert (await wait_run(client, run["id"], {"succeeded"}))["action"]["status"] == "external_succeeded"
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_async_missing_number_is_not_success(async_package, async_instance, db_names, standin):
    app = create_instance_app(async_instance, async_package, dsn(db_names()), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            run = await propose(client, "wo025-missing-task")
            submit = app.state.external_adapter.submit

            async def invalid_acceptance(call):
                result = await submit(call)
                return {**result, "task_id": ""}

            app.state.external_adapter.submit = invalid_acceptance
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            current = await wait_run(client, run["id"], {"needs_review"})
            assert current["action"]["status"] == "needs_review"
            assert current["external_calls"][0]["task_id"] is None
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_async_prepared_restart_sends_only_once(async_package, async_instance, db_names, standin):
    database = dsn(db_names())
    app = create_instance_app(async_instance, async_package, database, synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            run = await propose(client, "wo025-prepared-restart")
            action = run["action"]["id"]
            await client.post(f"/api/test/actions/{action}/arm-send-hold")
            approved = (await client.post(f"/api/actions/{action}/decision", json={"decision":"confirm"})).json()
            assert approved["status"] == "external_pending"
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 0
    restarted = create_instance_app(async_instance, async_package, database, synthetic_users=USERS)
    async with restarted.router.lifespan_context(restarted):
        async with await client_for(restarted) as client:
            await login(client, "alice")
            _, call = await accepted(client, run["id"])
            assert call["task_id"]
            replay = (await client.post(f"/api/actions/{action}/decision", json={"decision":"confirm"})).json()
            assert replay["replayed"] and replay["status"] == "external_pending"
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_async_submitting_restart_does_not_resend(async_package, async_instance, db_names, standin):
    name = db_names()
    app = create_instance_app(async_instance, async_package, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            run = await propose(client, "wo025-submitting-restart")
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            _, call = await accepted(client, run["id"])
            # 构造提交已到达、响应未落盘的持久化窗口；重启不得重复发送。
            with psycopg.connect(sync_dsn(name), autocommit=True) as conn:
                conn.execute("UPDATE foundation_external_calls SET status='submitting', task_id=NULL WHERE id=%s", (call["id"],))
    restarted = create_instance_app(async_instance, async_package, dsn(name), synthetic_users=USERS)
    async with restarted.router.lifespan_context(restarted):
        async with await client_for(restarted) as client:
            await login(client, "alice")
            current = (await client.get(f"/api/runs/{run['id']}")).json()
            assert current["status"] == "needs_review" and current["action"]["status"] == "needs_review"
            assert current["external_calls"][0]["task_id"] is None
            recovered = (await client.post(f"/api/runs/{run['id']}/external-refresh")).json()["run"]
            assert recovered["status"] == "waiting_external"
            assert recovered["external_calls"][0]["task_id"] == call["task_id"]
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_async_real_process_restart_after_acceptance(async_package, db_names, standin):
    """真实宿主退出后仅查询原编号，远端提交计数保持一次。"""
    from test_external_remediation_r1 import kill, launch_child, refresh, wait_run as process_wait
    import httpx

    name = db_names()
    host = None
    try:
        host, port = await asyncio.to_thread(
            launch_child, name, standin["base"], async_package, {"doc_exchange": standin["base"]})
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
            await login(client, "alice")
            session = await new_session(client)
            run = await propose(client, "wo025-real-process", session=session)
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            _, call = await accepted(client, run["id"])
            task_id = call["task_id"]
        kill(host)
        host = None
        host, port = await asyncio.to_thread(
            launch_child, name, standin["base"], async_package, {"doc_exchange": standin["base"]})
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
            await login(client, "alice")
            run_after = (await client.get(f"/api/runs/{run['id']}")).json()
            assert run_after["status"] == "waiting_external"
            assert run_after["external_calls"][0]["task_id"] == task_id
            assert any("仍在处理中" in item for item in (await refresh(client, run["id"]))["refresh"])
            await standin["client"].post(f"/test/tasks/{task_id}/complete", json=receipt())
            await refresh(client, run["id"])
            assert (await process_wait(client, run["id"], {"succeeded"}))["action"]["status"] == "external_succeeded"
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1
    finally:
        if host is not None:
            kill(host)


async def test_async_concurrent_completed_refresh_is_idempotent(async_package, async_instance, db_names, standin):
    app = create_instance_app(async_instance, async_package, dsn(db_names()), synthetic_users=USERS)
    original = app.state.domain.interpret_remote_write
    attempts = []
    async def counted(actor, context):
        attempts.append(context["call"]["id"])
        await asyncio.sleep(.1)
        return await original(actor, context)
    app.state.domain.interpret_remote_write = counted
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            session = await new_session(client)
            run = await propose(client, "wo025-concurrent-refresh", session=session)
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            _, call = await accepted(client, run["id"])
            await standin["client"].post(f"/test/tasks/{call['task_id']}/complete", json=receipt())
            await standin["client"].post("/test/query-sleep?ms=300")
            results = await asyncio.gather(*[
                client.post(f"/api/runs/{run['id']}/external-refresh") for _ in range(2)
            ])
            assert all(result.status_code == 200 for result in results)
            final = (await client.get(f"/api/runs/{run['id']}")).json()
            assert final["status"] == "succeeded" and final["action"]["status"] == "external_succeeded"
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1
            assert attempts == [call["id"]], "并发刷新只进入一次领域回执处理器"
            view = (await client.get(f"/api/sessions/{session}")).json()
            assert sum("外部交换发布完成" in m["content"] for m in view["messages"]) == 1
            async with app.state.sessions() as db:
                from sqlalchemy import select, func
                from foundation.actions import AuditRow
                count = (await db.execute(select(func.count()).select_from(AuditRow).where(
                    AuditRow.run_id == run["id"], AuditRow.event == "external_succeeded"))).scalar_one()
                assert count == 1, "并发刷新不得重复记录远端完成效果"


async def test_mapping_transaction_rolls_back_then_retries(async_package, async_instance, db_names, standin):
    """领域同库写入失败后回滚，只有成功的后续刷新可留下一个映射效果。"""
    name = db_names()
    app = create_instance_app(async_instance, async_package, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        with psycopg.connect(sync_dsn(name), autocommit=True) as conn:
            conn.execute("CREATE TABLE wo025_mapping_probe (call_id TEXT PRIMARY KEY)")
        original = app.state.domain.interpret_remote_write
        attempts = []
        async def mapping(actor, context):
            from sqlalchemy import text
            attempts.append(context["call"]["id"])
            await context["tx"].execute(text("INSERT INTO wo025_mapping_probe (call_id) VALUES (:id)"),
                                        {"id":context["call"]["id"]})
            if len(attempts) == 1:
                raise ExternalUncertain("合成映射校验未完成")
            return await original(actor, context)
        app.state.domain.interpret_remote_write = mapping
        async with await client_for(app) as client:
            await login(client, "alice")
            run = await propose(client, "wo025-mapping-rollback")
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            _, call = await accepted(client, run["id"])
            await standin["client"].post(f"/test/tasks/{call['task_id']}/complete", json=receipt())
            first = (await client.post(f"/api/runs/{run['id']}/external-refresh")).json()["run"]
            assert first["status"] == "needs_review"
            with psycopg.connect(sync_dsn(name)) as conn:
                assert conn.execute("SELECT count(*) FROM wo025_mapping_probe").fetchone()[0] == 0
            second = (await client.post(f"/api/runs/{run['id']}/external-refresh")).json()["run"]
            assert second["status"] == "succeeded"
            with psycopg.connect(sync_dsn(name)) as conn:
                assert conn.execute("SELECT count(*) FROM wo025_mapping_probe").fetchone()[0] == 1
            assert len(attempts) == 2
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_sync_unknown_concurrent_recovery_is_idempotent(tmp_path, db_names, standin):
    source = ROOT / "backend/domains/review_lab"
    package = tmp_path / "review_lab"
    shutil.copytree(source, package, ignore=shutil.ignore_patterns("__pycache__"))
    path = package / "manifest.json"
    manifest = json.loads(path.read_text())
    for service in manifest["external_services"]:
        if service["id"] == "review_lab.publish_service":
            service["lookup_by_request"] = True
    path.write_text(json.dumps(manifest, ensure_ascii=False))
    instance = InstanceConfig(id="review-lab", package="unused", external_services={"doc_exchange":standin["base"]})
    app = create_instance_app(instance, package, dsn(db_names()), synthetic_users=USERS)
    original = app.state.domain.interpret_remote_write
    attempts = []
    async def counted(actor, context):
        attempts.append(context["call"]["id"])
        await asyncio.sleep(.1)
        return await original(actor, context)
    app.state.domain.interpret_remote_write = counted
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            session = await new_session(client)
            run = await propose(client, "wo025-sync-recovery", session=session)
            submit = app.state.external_adapter.submit
            async def lost_response(call):
                await submit(call)
                raise ExternalUncertain("合成同步响应丢失")
            app.state.external_adapter.submit = lost_response
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            current = await wait_run(client, run["id"], {"needs_review"})
            call = current["external_calls"][0]
            app.state.external_adapter.submit = submit
            results = await asyncio.gather(*[client.post(f"/api/runs/{run['id']}/external-refresh") for _ in range(2)])
            assert all(r.status_code == 200 for r in results)
            final = (await client.get(f"/api/runs/{run['id']}")).json()
            assert final["status"] == "succeeded" and final["action"]["status"] == "external_succeeded"
            assert attempts == [call["id"]]
            view = (await client.get(f"/api/sessions/{session}")).json()
            assert sum("外部交换发布完成" in m["content"] for m in view["messages"]) == 1
            async with app.state.sessions() as db:
                from sqlalchemy import select, func
                from foundation.actions import AuditRow
                count = (await db.execute(select(func.count()).select_from(AuditRow).where(
                    AuditRow.run_id == run["id"], AuditRow.event == "external_succeeded"))).scalar_one()
                assert count == 1
            assert (await standin["client"].get("/test/stats")).json()["posts"]["/exchange/publish"] == 1


async def test_concurrent_stale_query_cannot_undo_success(async_package, async_instance, db_names, standin):
    app = create_instance_app(async_instance, async_package, dsn(db_names()), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            run = await propose(client, "wo025-stale-query")
            await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
            _, call = await accepted(client, run["id"])
            await standin["client"].post(f"/test/tasks/{call['task_id']}/complete", json=receipt())
            query = app.state.external_adapter.query_task
            queries = 0
            success_returned = asyncio.Event()
            async def competing(call_record):
                nonlocal queries
                queries += 1
                if queries == 1:
                    await success_returned.wait()
                    raise ExternalUncertain("较晚到达的旧查询不确定")
                return await query(call_record)
            app.state.external_adapter.query_task = competing
            async def good_refresh():
                result = await client.post(f"/api/runs/{run['id']}/external-refresh")
                success_returned.set()
                return result
            stale = asyncio.create_task(client.post(f"/api/runs/{run['id']}/external-refresh"))
            while queries < 1:
                await asyncio.sleep(.01)
            good = await good_refresh()
            late = await stale
            assert good.status_code == late.status_code == 200
            assert any("已处理" in note and "不重发" in note for note in late.json()["refresh"])
            final = (await client.get(f"/api/runs/{run['id']}")).json()
            assert final["status"] == "succeeded" and final["action"]["status"] == "external_succeeded"
            assert final["external_calls"][0]["status"] == "succeeded"


async def test_manifest_guards_and_adapter_allowlist(async_package, standin):
    manifest = read_manifest(async_package)
    assert next(x for x in manifest.external_services if x.id == "review_lab.publish_service").mode == "async"
    path = async_package / "manifest.json"
    data = json.loads(path.read_text())
    read_scene = next(x for x in data["scenes"] if x["effect"] == "read")
    read_scene["external"] = ["review_lab.publish_service"]
    path.write_text(json.dumps(data, ensure_ascii=False))
    with pytest.raises(ContractError, match="只读场景不能声明远端正式变更"):
        read_manifest(async_package)
    call = ExternalCall(service_id="unused", mode="invalid", effect="formal_change")
    adapter = ExternalAdapter({})
    # 服务存在但组合不在白名单时仍拒绝。
    class Service:
        base_url = standin["base"]
        timeout = 1
    adapter.services["unused"] = Service()
    with pytest.raises(ExternalRejected, match="组合未声明"):
        await adapter.submit(call)
