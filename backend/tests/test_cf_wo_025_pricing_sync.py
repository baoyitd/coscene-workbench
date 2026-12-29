"""CF-WO-025：报价调价推送候选、异步回执与领域台账。"""
from __future__ import annotations

import asyncio
import time

import pytest
import pytest_asyncio
from conftest import INSTANCES, USERS, client_for, dsn, login, wait_run
from foundation.contracts import ContractError, InstanceConfig
from foundation.instance import create_instance_app

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def pricing_sync(db_names, standin):
    name = db_names()
    instance, root = INSTANCES[1]
    configured = InstanceConfig(id=instance.id, package=instance.package,
                                external_services={"dealer_sync":standin["base"]})
    app = create_instance_app(configured, root, dsn(name), synthetic_users=USERS)
    async with app.router.lifespan_context(app):
        async with await client_for(app) as client:
            await login(client, "alice")
            yield {"app":app, "client":client, "remote":standin["client"], "db":name}


async def proposal(client, request_id, object_id="Q901", version="1"):
    response = await client.post("/api/runs", json={
        "request_id":request_id, "scene_id":"pricing_lab.propose_price_sync",
        "page":{"page_id":"pricing_lab.board_mixed", "object":{"type":"pricing_lab.quote",
                 "id":object_id,"version":version},"draft":{}}, "delay_ms":5})
    assert response.status_code == 202, response.text
    return await wait_run(client, response.json()["id"], {"waiting_action"})


async def accepted(client, run_id):
    deadline = time.monotonic()+15
    while time.monotonic() < deadline:
        run = (await client.get(f"/api/runs/{run_id}")).json()
        if run["external_calls"] and run["external_calls"][0]["status"] == "accepted":
            return run, run["external_calls"][0]
        await asyncio.sleep(.05)
    raise AssertionError(run)


async def test_formal_sync_approval_receipt_and_owner_isolation(pricing_sync):
    client, remote = pricing_sync["client"], pricing_sync["remote"]
    run = await proposal(client, "wo025-price-approve")
    assert (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 0
    assert (await client.get("/api/business/sync-tasks")).json() == []
    response = await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
    assert response.status_code == 200 and response.json()["status"] == "external_pending"
    replay = await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
    assert replay.status_code == 200 and replay.json()["replayed"]
    waiting, call = await accepted(client, run["id"])
    assert waiting["status"] == "waiting_external" and call["task_id"]
    rows = (await client.get("/api/business/sync-tasks")).json()
    assert len(rows) == 1 and rows[0]["status"] == "accepted" and rows[0]["task_id"] == call["task_id"]
    assert rows[0]["order"] == run["action"]["payload"]["order"]
    running = await client.post(f"/api/runs/{run['id']}/external-refresh")
    assert any("仍在处理中" in item for item in running.json()["refresh"])
    result = {"object_id":"Q901", "version":"1", "order":rows[0]["order"],
              "local_task_id":rows[0]["id"], "receipt_id":"synthetic-receipt-1"}
    assert (await remote.post(f"/test/tasks/{call['task_id']}/complete", json=result)).status_code == 200
    refresh = await asyncio.gather(*[client.post(f"/api/runs/{run['id']}/external-refresh") for _ in range(2)])
    assert all(item.status_code == 200 for item in refresh)
    final = await wait_run(client, run["id"], {"succeeded"})
    assert final["action"]["status"] == "external_succeeded"
    rows = (await client.get("/api/business/sync-tasks")).json()
    assert len(rows) == 1 and rows[0]["status"] == "succeeded" and rows[0]["receipt"] == result
    assert (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 1
    async with await client_for(pricing_sync["app"], base="http://bob.test") as bob:
        await login(bob, "bob")
        assert (await bob.get("/api/business/sync-tasks")).json() == []
        assert (await bob.post(f"/api/runs/{run['id']}/external-refresh")).status_code == 404


async def test_reject_and_stale_confirm_never_submit(pricing_sync):
    client, remote = pricing_sync["client"], pricing_sync["remote"]
    rejected = await proposal(client, "wo025-price-reject")
    assert (await client.post(f"/api/actions/{rejected['action']['id']}/decision", json={"decision":"reject"})).status_code == 200
    assert (await client.get(f"/api/actions/{rejected['action']['id']}")).json()["status"] == "rejected"
    stale = await proposal(client, "wo025-price-stale")
    changed = await client.post("/api/domain/operations/pricing_lab.mark_reviewed", json={"id":"Q901", "version":"1"})
    assert changed.status_code == 200
    decision = await client.post(f"/api/actions/{stale['action']['id']}/decision", json={"decision":"confirm"})
    assert decision.status_code == 409
    assert (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 0
    assert (await client.get("/api/business/sync-tasks")).json() == []


async def test_bad_receipt_keeps_task_for_review(pricing_sync):
    client, remote = pricing_sync["client"], pricing_sync["remote"]
    run = await proposal(client, "wo025-price-bad-receipt")
    await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
    _, call = await accepted(client, run["id"])
    row = (await client.get("/api/business/sync-tasks")).json()[0]
    invalid = {"object_id":"Q901", "version":"1", "order":{**row["order"], "discount":50},
               "local_task_id":row["id"], "receipt_id":"forged"}
    await remote.post(f"/test/tasks/{call['task_id']}/complete", json=invalid)
    refreshed = (await client.post(f"/api/runs/{run['id']}/external-refresh")).json()["run"]
    assert refreshed["status"] == "needs_review" and refreshed["action"]["status"] == "needs_review"
    row = (await client.get("/api/business/sync-tasks")).json()[0]
    assert row["status"] == "needs_review" and row["receipt"] is None
    assert (await remote.get("/test/stats")).json()["posts"]["/tasks"] == 1


async def test_repeated_refresh_returns_connections(pricing_sync):
    client = pricing_sync["client"]
    run = await proposal(client, "wo025-refresh-connections")
    await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision":"confirm"})
    await accepted(client, run["id"])
    pool = pricing_sync["app"].state.sessions.kw["bind"].pool
    before = pool.checkedout()
    for _ in range(6):
        assert (await client.post(f"/api/runs/{run['id']}/external-refresh")).status_code == 200
    after = pool.checkedout()
    assert after == before, f"刷新前占用连接 {before}，六次刷新后 {after}"


async def test_tasks_page_is_objectless_and_binding_remains_required(pricing_sync):
    client = pricing_sync["client"]
    page = next(x for x in (await client.get("/api/catalog")).json()["pages"] if x["id"] == "pricing_lab.sync_tasks")
    assert page["object_type"] is None and page["chat_slot"] == "side"
    assert (await client.get("/api/pages/pricing_lab.sync_tasks/runs")).status_code == 200
    assert (await client.get("/api/pages/pricing_lab.sync_tasks/runs", params={"object_type":"pricing_lab.quote", "object_id":"Q901"})).status_code == 422
    response = await client.post("/api/runs", json={"request_id":"wo025-invalid-task-page", "scene_id":"pricing_lab.propose_price_sync",
        "page":{"page_id":"pricing_lab.sync_tasks","object":None,"draft":{}}})
    assert response.status_code == 422
    unbound = InstanceConfig(id="pricing-lab",package="backend/domains/pricing_lab")
    with pytest.raises(ContractError, match="缺少服务端可信地址"):
        create_instance_app(unbound, INSTANCES[1][1], dsn(pricing_sync["db"]), synthetic_users=USERS)
